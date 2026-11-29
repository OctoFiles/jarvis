"""Google Drive: Dateien auflisten, suchen, hochladen, herunterladen.

Nutzt den gemeinsamen Google-Zugang (jarvis.google_oauth). Voraussetzung:
einmal mit dem Desktop-Client anmelden (google_konto action=login) und die
Drive-API im Cloud-Projekt aktivieren.
"""
import json
import mimetypes
import os
import urllib.error
import urllib.parse
import urllib.request

from jarvis import google_oauth as oauth

TOOL = {
    "name": "google_drive",
    "description": (
        "Echtes Google Drive: action='liste' zeigt die letzten Dateien, "
        "action='suche' sucht per Name (query), action='hochladen' laedt eine "
        "lokale Datei hoch (pfad), action='herunterladen' speichert eine "
        "Drive-Datei lokal (id, ziel). Braucht den Google-Login mit "
        "Drive-Rechten."
    ),
    "parameters": {
        "action": {"type": "string", "description": "liste | suche | hochladen | herunterladen"},
        "query": {"type": "string", "description": "Suchbegriff im Dateinamen (action=suche)"},
        "anzahl": {"type": "integer", "description": "Wie viele Treffer (1-50, Standard 10)"},
        "pfad": {"type": "string", "description": "Lokale Datei zum Hochladen (action=hochladen)"},
        "id": {"type": "string", "description": "Drive-Datei-ID (action=herunterladen)"},
        "ziel": {"type": "string", "description": "Zielpfad lokal (action=herunterladen), z.B. Downloads/plan.pdf"},
    },
    "required": [],
    "tier": 2,
}

_FILES = "https://www.googleapis.com/drive/v3/files"
_UPLOAD = "https://www.googleapis.com/upload/drive/v3/files"


def _token_error():
    return False, ("Google Drive ist noch nicht freigeschaltet. Einmal mit dem "
                   "Desktop-Client anmelden (google_konto action='login') und "
                   "die Drive-API im Cloud-Projekt aktivieren.")


def _hint(status, data):
    if status == 401:
        return _token_error()[1]
    if status == 403:
        return ("Google verweigert den Zugriff (403): Drive-Recht fehlt im "
                "Login (neu anmelden) oder die Drive-API ist nicht aktiviert.")
    detail = data.get("error", {})
    if isinstance(detail, dict):
        detail = detail.get("message") or detail
    return "Google-Fehler (HTTP %s): %s" % (status, detail or data)


def _request(url, method="GET", body=None, headers=None, raw=False):
    token = oauth.access_token()
    if not token:
        return 0, (b"" if raw else {})
    hdrs = {"Authorization": "Bearer " + token, "User-Agent": "Jarvis/1.0"}
    hdrs.update(headers or {})
    req = urllib.request.Request(url, data=body, headers=hdrs, method=method)
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            data = resp.read()
            if raw:
                return resp.status, data
            text = data.decode("utf-8", "replace")
            return resp.status, (json.loads(text) if text.strip() else {})
    except urllib.error.HTTPError as exc:
        data = exc.read()
        if raw:
            return exc.code, data
        try:
            return exc.code, json.loads(data.decode("utf-8", "replace"))
        except ValueError:
            return exc.code, {"raw": data[:300].decode("utf-8", "replace")}
    except Exception as exc:
        return 0, (b"" if raw else {"error": str(exc)})


def _fmt(size):
    try:
        value = float(size)
    except (TypeError, ValueError):
        return "?"
    for unit in ("B", "KB", "MB", "GB"):
        if value < 1024 or unit == "GB":
            return ("%.0f %s" % (value, unit)) if unit == "B" else ("%.1f %s" % (value, unit))
        value /= 1024.0
    return "?"


def _list(q, anzahl, label):
    limit = max(1, min(50, int(anzahl or 10)))
    params = {
        "pageSize": str(limit),
        "orderBy": "modifiedTime desc",
        "fields": "files(id,name,mimeType,size,modifiedTime,webViewLink)",
    }
    if q:
        params["q"] = q
    url = _FILES + "?" + urllib.parse.urlencode(params)
    status, data = _request(url)
    if status != 200:
        return False, _hint(status, data)
    files = data.get("files") or []
    if not files:
        return True, "Nichts gefunden in Drive%s." % (" fuer '%s'" % q if q else "")
    rows = ["- %s (%s, %s) id=%s" % (f.get("name"), _fmt(f.get("size")),
                                     str(f.get("modifiedTime") or "")[:10], f.get("id"))
            for f in files]
    return True, "%s (%d):\n%s" % (label, len(rows), "\n".join(rows))


def _upload(pfad):
    raw = str(pfad or "").strip().strip('"')
    path = os.path.expandvars(os.path.expanduser(raw))
    if not os.path.isabs(path):
        path = os.path.join(os.path.expanduser("~"), "Downloads", path)
    if not os.path.isfile(path):
        return False, "Die Datei '%s' gibt es nicht." % raw
    name = os.path.basename(path)
    mime = mimetypes.guess_type(name)[0] or "application/octet-stream"
    with open(path, "rb") as fh:
        content = fh.read()
    boundary = "jarvis-boundary-7f3a"
    meta = json.dumps({"name": name}).encode("utf-8")
    body = b"".join([
        b"--" + boundary.encode() + b"\r\n",
        b"Content-Type: application/json; charset=UTF-8\r\n\r\n", meta, b"\r\n",
        b"--" + boundary.encode() + b"\r\n",
        ("Content-Type: %s\r\n\r\n" % mime).encode(), content, b"\r\n",
        b"--" + boundary.encode() + b"--\r\n",
    ])
    url = _UPLOAD + "?uploadType=multipart&fields=id,name,webViewLink"
    status, data = _request(url, method="POST", body=body, headers={
        "Content-Type": "multipart/related; boundary=" + boundary})
    if status in (200, 201):
        link = data.get("webViewLink") or ""
        return True, "Hochgeladen: %s (%s).%s" % (
            data.get("name") or name, _fmt(len(content)),
            (" " + link) if link else "")
    return False, _hint(status, data)


def _download(file_id, ziel):
    if not str(file_id or "").strip():
        return False, "Fuer action='herunterladen' brauche ich die id."
    url = _FILES + "/" + str(file_id).strip() + "?alt=media"
    status, payload = _request(url, raw=True)
    if status != 200:
        if status in (400, 403, 404):
            return False, ("Datei nicht ladbar (HTTP %s). Google-Dokumente "
                           "(.gdoc/.gsheet) muessen erst exportiert werden."
                           % status)
        return False, "Download fehlgeschlagen (HTTP %s)." % status
    target = str(ziel or "").strip().strip('"') or "drive_download.bin"
    target = os.path.expandvars(os.path.expanduser(target))
    if not os.path.isabs(target):
        target = os.path.join(os.path.expanduser("~"), "Downloads", target)
    os.makedirs(os.path.dirname(target) or ".", exist_ok=True)
    with open(target, "wb") as fh:
        fh.write(payload)
    return True, "Gespeichert: %s (%s)." % (target, _fmt(len(payload)))


def run(action: str = "liste", query: str = "", anzahl: int = 10, pfad: str = "",
        id: str = "", ziel: str = ""):
    what = str(action or "liste").strip().lower()
    if not oauth.access_token():
        return _token_error()
    if what in ("liste", "list"):
        return _list("trashed=false", anzahl, "Letzte Dateien in Drive")
    if what in ("suche", "suchen", "search"):
        if not str(query or "").strip():
            return False, "Wonach soll ich suchen? (query=...)"
        safe = str(query).replace("'", "\\'")
        return _list("name contains '%s' and trashed=false" % safe, anzahl,
                     "Treffer fuer '%s'" % query)
    if what in ("hochladen", "upload", "hoch"):
        return _upload(pfad)
    if what in ("herunterladen", "download", "runter"):
        return _download(id, ziel)
    return False, ("Unbekannte Aktion '%s'. Erlaubt: liste, suche, hochladen, "
                   "herunterladen." % what)
