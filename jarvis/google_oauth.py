"""Ein gemeinsamer Google-Login fuer alle Google-Dienste.

Warum das hier existiert: Google erlaubt beim Geraete-Login (Client-Typ
"TVs and Limited Input devices") nur einen winzigen Teil der Scopes - Kalender
und Tabellen gehen, Gmail/Drive/Tasks/Kontakte nicht ("Invalid device flow
scope"). Mit einem Client vom Typ "Desktop app" laeuft dagegen der normale
Browser-Login ueber 127.0.0.1, und der darf ALLE Scopes.

Beide Wege landen im selben Tresor, damit jedes Google-Werkzeug dasselbe
Refresh-Token benutzt:

    GOOGLE_CLIENT_ID / GOOGLE_CLIENT_SECRET   OAuth-Client aus der Console
    GOOGLE_REFRESH_TOKEN                     ein Token fuer alles
    GOOGLE_SCOPES                            welche Rechte drin sind
    GOOGLE_CLIENT_KIND                       "desktop" oder "device"

Die Console-Arbeit ist damit einmalig: ein Client, eine Anmeldung, alle
Dienste. Neue Dienste brauchen nur mehr Scopes in derselben Anmeldung.
"""
import http.server
import json
import os
import socket
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

from jarvis import secrets_store

_AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
_TOKEN_URL = "https://oauth2.googleapis.com/token"
_DEVICE_URL = "https://oauth2.googleapis.com/device/code"
_TIMEOUT = 20

# Scopes, die der Geraete-Login (TV-Client) akzeptiert.
SCOPES_DEVICE = [
    "https://www.googleapis.com/auth/calendar",
    "https://www.googleapis.com/auth/spreadsheets",
    "https://www.googleapis.com/auth/userinfo.profile",
]

# Alles, was mit einem Desktop-Client in EINEM Login geht.
SCOPES_FULL = [
    "https://www.googleapis.com/auth/calendar",
    "https://www.googleapis.com/auth/spreadsheets",
    "https://www.googleapis.com/auth/gmail.modify",
    "https://www.googleapis.com/auth/drive",
    "https://www.googleapis.com/auth/tasks",
    "https://www.googleapis.com/auth/contacts",
    "https://www.googleapis.com/auth/userinfo.profile",
]


# ---------------------------------------------------------------------------
# Tresor
# ---------------------------------------------------------------------------
def _env(name: str) -> str:
    return str(secrets_store.get(name) or "").strip()


def client_id() -> str:
    return _env("GOOGLE_CLIENT_ID")


def client_secret() -> str:
    return _env("GOOGLE_CLIENT_SECRET")


def client_kind() -> str:
    """'desktop' (Browser-Login, alle Scopes) oder 'device' (Geraetecode)."""
    kind = _env("GOOGLE_CLIENT_KIND").lower()
    if kind in ("desktop", "device"):
        return kind
    return "device"


def granted_scopes() -> list:
    return [s for s in _env("GOOGLE_SCOPES").split() if s]


def _store_client(cid: str, secret: str, kind: str) -> None:
    secrets_store.set_value("GOOGLE_CLIENT_ID", cid)
    secrets_store.set_value("GOOGLE_CLIENT_SECRET", secret)
    secrets_store.set_value("GOOGLE_CLIENT_KIND", kind)


# ---------------------------------------------------------------------------
# Client-JSON aus der Console
# ---------------------------------------------------------------------------
def _find_json(raw: str) -> str:
    raw = str(raw or "").strip().strip('"')
    if not raw:
        return ""
    for base in (raw, os.path.join(os.path.expanduser("~"), "Downloads", raw)):
        path = os.path.expandvars(os.path.expanduser(base))
        if os.path.isfile(path):
            return path
    downloads = os.path.join(os.path.expanduser("~"), "Downloads")
    name = os.path.basename(raw).strip()
    import glob
    hits = sorted(glob.glob(os.path.join(downloads, "*" + name + "*")))
    if not hits:
        hits = sorted(glob.glob(os.path.join(downloads, "*client_secret*.json")))
    return hits[-1] if hits else ""


def import_client_json(raw: str):
    """Liest die Console-JSON. Erkennt selbst, ob Desktop- oder TV-Client."""
    path = _find_json(raw.strip('"').strip())
    if not path:
        return False, ("Die Datei '%s' finde ich nicht. Nenne den vollen Pfad "
                       "(z.B. C:\\Users\\<du>\\Downloads\\client_secret_....json)."
                       % raw), ""
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError) as exc:
        return False, ("Die Datei '%s' ist nicht lesbar: %s"
                       % (os.path.basename(path), exc)), ""
    block = data.get("installed") or data.get("web") or {}
    cid = str(block.get("client_id") or "").strip()
    secret = str(block.get("client_secret") or "").strip()
    if not (cid and secret):
        return False, ("In '%s' fehlen client_id/client_secret - ist das die "
                       "OAuth-Client-JSON?" % os.path.basename(path)), ""
    redirects = [str(u) for u in (block.get("redirect_uris") or [])]
    loopback = any("localhost" in u or "127.0.0.1" in u for u in redirects)
    # "Desktop app" hat localhost-Redirects und darf alle Scopes; der
    # TV-Client (redirect_uris leer) kann nur Geraetecode.
    kind = "desktop" if (loopback or block.get("client_type") == "installed") else "device"
    _store_client(cid, secret, kind)
    scopes = SCOPES_FULL if kind == "desktop" else SCOPES_DEVICE
    return True, (
        "Client '%s' uebernommen (%s). Rechte: %d Scope(s)."
        % (os.path.basename(path),
           "Desktop-Login - alle Dienste" if kind == "desktop" else "Geraete-Login - nur Kalender/Tabellen",
           len(scopes))
    ), kind


# ---------------------------------------------------------------------------
# Net
# ---------------------------------------------------------------------------
def _post(url: str, payload: dict):
    body = urllib.parse.urlencode(payload).encode("utf-8")
    req = urllib.request.Request(url, data=body, headers={
        "Content-Type": "application/x-www-form-urlencoded",
        "Accept": "application/json", "User-Agent": "Jarvis/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=_TIMEOUT) as resp:
            text = resp.read().decode("utf-8", "replace")
            return resp.status, (json.loads(text) if text.strip() else {})
    except urllib.error.HTTPError as exc:
        text = exc.read().decode("utf-8", "replace")
        try:
            data = json.loads(text) if text.strip() else {}
        except ValueError:
            data = {"raw": text[:300]}
        return exc.code, data
    except Exception as exc:
        return 0, {"error": "netz", "error_description": str(exc)}


def access_token(force: bool = False) -> str:
    """Access-Token aus dem Refresh-Token (erneuert automatisch)."""
    refresh = _env("GOOGLE_REFRESH_TOKEN")
    cid, secret = client_id(), client_secret()
    if not (refresh and cid and secret):
        return ""
    status, data = _post(_TOKEN_URL, {
        "client_id": cid, "client_secret": secret,
        "refresh_token": refresh, "grant_type": "refresh_token",
    })
    if status == 200:
        return str(data.get("access_token") or "")
    return ""


# ---------------------------------------------------------------------------
# Geraete-Login (TV-Client)
# ---------------------------------------------------------------------------
_LOGIN = {"running": False, "until": 0.0, "last": "", "code": "", "url": ""}
_LOCK = threading.Lock()


def _poll_device(device_code: str, interval: float, expires_in: float, scopes: list):
    until = time.time() + float(expires_in or 600)
    with _LOCK:
        _LOGIN.update({"running": True, "until": until, "last": ""})
    cid, secret = client_id(), client_secret()
    while time.time() < until:
        time.sleep(interval)
        status, data = _post(_TOKEN_URL, {
            "client_id": cid, "client_secret": secret,
            "device_code": device_code,
            "grant_type": "urn:ietf:params:oauth:grant-type:device_code",
        })
        if status == 200:
            _save_token(data, scopes)
            with _LOCK:
                _LOGIN.update({"running": False, "until": 0.0, "last": "ok"})
            return
        err = str(data.get("error") or "")
        if err == "slow_down":
            interval += 5
        elif err not in ("authorization_pending", ""):
            with _LOCK:
                _LOGIN.update({"running": False, "until": 0.0, "last": err})
            return
    with _LOCK:
        _LOGIN.update({"running": False, "until": 0.0, "last": "abgelaufen"})


def _login_device(scopes: list):
    cid = client_id()
    status, data = _post(_DEVICE_URL, {"client_id": cid, "scope": " ".join(scopes)})
    if status != 200:
        return False, ("Google lehnt den Geraete-Login ab (HTTP %s): %s. Fuer "
                       "Gmail/Drive/Tasks brauchst du einen Client vom Typ "
                       "'Desktop app'."
                       % (status, data.get("error_description") or data.get("error") or data))
    code = str(data.get("user_code") or "")
    url = str(data.get("verification_url") or "https://www.google.com/device")
    with _LOCK:
        _LOGIN.update({"code": code, "url": url})
    threading.Thread(target=_poll_device, daemon=True, name="google-device",
                     args=(str(data.get("device_code") or ""),
                           float(data.get("interval") or 5),
                           float(data.get("expires_in") or 600), scopes)).start()
    return True, ("Geh auf %s und gib %s ein. Danach ist Google dauerhaft "
                  "verbunden." % (url, code))


# ---------------------------------------------------------------------------
# Browser-Login ueber 127.0.0.1 (Desktop-Client)
# ---------------------------------------------------------------------------
class _Catcher(http.server.BaseHTTPRequestHandler):
    code = ""
    error = ""

    def do_GET(self):  # noqa: N802
        query = urllib.parse.urlparse(self.path).query
        params = urllib.parse.parse_qs(query)
        type(self).code = (params.get("code") or [""])[0]
        type(self).error = (params.get("error") or [""])[0]
        body = ("<html><meta charset='utf-8'><body style='font-family:sans-serif'>"
                "<h2>Fertig.</h2><p>Du kannst das Fenster schliessen und Jarvis "
                "weiter benutzen.</p></body></html>").encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _save_token(data: dict, scopes: list) -> None:
    refresh = str(data.get("refresh_token") or "")
    if refresh:
        secrets_store.set_value("GOOGLE_REFRESH_TOKEN", refresh)
    secrets_store.set_value("GOOGLE_SCOPES", " ".join(scopes))
    with _LOCK:
        _LOGIN.update({"last": "ok"})


def _login_loopback(scopes: list, timeout: float = 300.0):
    cid, secret = client_id(), client_secret()
    port = _free_port()
    redirect = "http://localhost:%d/" % port
    params = {
        "client_id": cid,
        "redirect_uri": redirect,
        "response_type": "code",
        "scope": " ".join(scopes),
        "access_type": "offline",
        "prompt": "consent",
    }
    url = _AUTH_URL + "?" + urllib.parse.urlencode(params)
    _Catcher.code, _Catcher.error = "", ""
    server = http.server.HTTPServer(("127.0.0.1", port), _Catcher)
    thread = threading.Thread(target=server.handle_request, daemon=True,
                              name="google-loopback")
    thread.start()
    opened = False
    try:
        import webbrowser
        opened = bool(webbrowser.open(url))
        if not opened:
            try:
                from jarvis.utils import platform_compat

                platform_compat.open_uri(url)
                opened = True
            except Exception:
                opened = False
    except Exception:
        opened = False
    thread.join(timeout)
    server.server_close()
    if not _Catcher.code:
        hint = ("" if opened else " (Browser liess sich nicht oeffnen: %s)" % url)
        return False, ("Der Browser-Login wurde nicht abgeschlossen"
                       + (" - Google meldete: %s" % _Catcher.error if _Catcher.error else "")
                       + hint)
    status, data = _post(_TOKEN_URL, {
        "client_id": cid, "client_secret": secret, "code": _Catcher.code,
        "grant_type": "authorization_code", "redirect_uri": redirect,
    })
    if status != 200 or not data.get("refresh_token"):
        return False, ("Google hat den Code abgelehnt (HTTP %s): %s"
                       % (status, data.get("error_description") or data.get("error") or data))
    _save_token(data, scopes)
    return True, ("Angemeldet - %d Rechte in einem Token (Kalender, Gmail, "
                  "Drive, Tasks, Kontakte)." % len(scopes))


# ---------------------------------------------------------------------------
# Einstieg
# ---------------------------------------------------------------------------
def login(scopes: list = None, client_json: str = ""):
    """Meldet bei Google an - ein Token fuer alle Dienste."""
    note = ""
    if str(client_json or "").strip():
        result = import_client_json(client_json)
        if not result[0]:
            return False, result[1]
        note = result[1] + " "
    if not (client_id() and client_secret()):
        return False, ("Es fehlt der Google-OAuth-Client. Lade in der Cloud "
                       "Console (console.cloud.google.com/apis/credentials) "
                       "eine Client-JSON herunter und nenne mir den Pfad - "
                       "ich uebernehme sie selbst.")
    kind = client_kind()
    wanted = list(scopes or (SCOPES_FULL if kind == "desktop" else SCOPES_DEVICE))
    if kind == "desktop":
        ok, msg = _login_loopback(wanted)
    else:
        ok, msg = _login_device(wanted)
    return ok, note + msg


def status() -> str:
    refresh = _env("GOOGLE_REFRESH_TOKEN")
    scopes = granted_scopes()
    if not (client_id() and client_secret()):
        return ("Noch kein Google-Client hinterlegt. Einmalig in der Console "
                "eine Client-JSON erzeugen - danach nie wieder.")
    if not refresh:
        return ("Client ist hinterlegt (%s-Login), aber noch nicht angemeldet."
                % client_kind())
    token = access_token()
    if not token:
        return ("Anmeldung ist da, aber Google gibt kein Token mehr - meist "
                "laeuft die App im Modus 'Testing' (7 Tage). Neu anmelden oder "
                "die App in der Console auf 'In production' stellen.")
    return ("Verbunden (%d Rechte): %s. Das gilt fuer alle Google-Werkzeuge."
            % (len(scopes), ", ".join(s.split("/auth/")[-1] for s in scopes) or "?"))
