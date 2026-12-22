"""Google Keep: echte Notizen anlegen, lesen, suchen, abhaken, loeschen.

Google hat fuer private Konten KEINE oeffentliche Keep-API (die offizielle
keep.googleapis.com gilt nur fuer Workspace-Enterprise). Dieses Werkzeug nutzt
deshalb den inoffiziellen Client ``gkeepapi``, der die Keep-App nachbildet.

Anmeldung (einmalig):
* Google-Konto -> Sicherheit -> App-Passwoerter (16 Zeichen). Das Passwort
  wird NUR fuer die eine Anmeldung benutzt und danach aus dem Tresor geloescht.
* Gespeichert bleibt der sogenannte Master-Token (GOOGLE_KEEP_MASTER) plus
  die Adresse (GOOGLE_KEEP_EMAIL). Damit laufen alle Aktionen ohne Nachfrage.

Fehlt der Token, oeffnet action='login' die Eingabefelder im Jarvis-Fenster.
"""
from __future__ import annotations

import json
import urllib.request
import uuid

from jarvis import secrets_store

TOOL = {
    "name": "google_keep",
    "description": (
        "Echter Google Keep: action='erstellen' legt eine Notiz an (titel, "
        "inhalt), action='liste' zeigt die Notizen, action='suchen' sucht "
        "(query), action='abhaken' archiviert eine Notiz, action='loeschen' "
        "entfernt sie, action='login' meldet das Konto einmalig an, "
        "action='status' sagt, ob Keep bereit ist."
    ),
    "parameters": {
        "action": {"type": "string",
                   "description": "status | login | erstellen | liste | suchen | abhaken | loeschen"},
        "titel": {"type": "string",
                  "description": "Titel der Notiz (action=erstellen/abhaken/loeschen)"},
        "inhalt": {"type": "string",
                   "description": "Text der Notiz (action=erstellen)"},
        "query": {"type": "string",
                  "description": "Suchbegriff (action=suchen)"},
        "suche": {"type": "string",
                  "description": "Alias fuer query (action=suchen/suche)"},
        "limit": {"type": "integer",
                  "description": "Wie viele Notizen anzeigen (Standard 10)"},
        "email": {"type": "string",
                  "description": "action=login: Google-Adresse (sonst automatisch)"},
        "oauth_token": {"type": "string",
                        "description": ("action=login: Wert des Cookies oauth_token "
                                        "von accounts.google.com/EmbeddedSetup")},
        "passwort": {"type": "string",
                     "description": ("action=login: App-Passwort (funktioniert bei "
                                     "den meisten Konten nicht mehr)")},
    },
    "required": [],
    "tier": 2,
}

_MASTER = "GOOGLE_KEEP_MASTER"
_EMAIL = "GOOGLE_KEEP_EMAIL"
_DEVICE = "GOOGLE_KEEP_ANDROID_ID"
_OAUTH = "GOOGLE_KEEP_OAUTH_TOKEN"
_PASSWORD = "GOOGLE_KEEP_PASSWORD"

# Einmal aufgebaute Verbindung (Keep-Sync ist teuer, nicht bei jeder Aktion neu).
_CLIENT = {"keep": None, "key": ""}


class _NeedLogin(Exception):
    """Kein Master-Token im Tresor - der Nutzer muss sich einmal anmelden."""


# ---------------------------------------------------------------------------
def _android_id() -> str:
    stored = str(secrets_store.get(_DEVICE) or "").strip()
    if stored:
        return stored
    value = uuid.uuid4().hex[:16]
    secrets_store.set_value(_DEVICE, value)
    return value


def _my_email() -> str:
    """Adresse aus dem vorhandenen Google-Login (ohne Nachfrage)."""
    try:
        from jarvis import google_oauth as oauth
        token = oauth.access_token()
        if not token:
            return ""
        req = urllib.request.Request(
            "https://gmail.googleapis.com/gmail/v1/users/me/profile",
            headers={"Authorization": "Bearer " + token})
        with urllib.request.urlopen(req, timeout=15) as resp:
            data = json.loads(resp.read().decode("utf-8", "replace"))
        return str(data.get("emailAddress") or "").strip()
    except Exception:
        return ""


def _exchange(email: str, value: str):
    """Cookie (oauth2_4/...) oder App-Passwort -> Master-Token (aas_et/...).

    Rueckgabe: (master, fehler). Google nimmt fuer diesen Endpunkt seit 2025
    keine App-Passwoerter mehr an - der Cookie ist der einzige Weg.
    """
    try:
        import gpsoauth
    except Exception as exc:
        return "", "Keep-Client fehlt (%s)" % exc
    device = _android_id()
    try:
        if str(value or "").startswith("oauth2"):
            resp = gpsoauth.exchange_token(email, value, device)
        else:
            resp = gpsoauth.perform_master_login(email, value, device)
    except Exception as exc:
        return "", str(exc)
    master = str(resp.get("Token") or "")
    if not master:
        return "", str(resp.get("Error") or "unbekannt")
    return master, ""


def _save_master(email: str, master: str) -> None:
    secrets_store.set_value(_MASTER, master)
    secrets_store.set_value(_EMAIL, email)
    _CLIENT.update({"keep": None, "key": ""})


def _refresh_from_cookie() -> bool:
    """Frischen Cookie aus dem Tresor einloesen (nach Passwortwechsel).

    Der Nutzer tippt den Cookie in das Feld der App, der Tresor haelt ihn als
    GOOGLE_KEEP_OAUTH_TOKEN. Bei der naechsten Keep-Aktion wird er hier
    sofort umgetauscht - der Wert ist nur einmal gueltig, deshalb passiert das
    ohne zweiten Extra-Befehl.
    """
    cookie = str(secrets_store.get(_OAUTH) or "").strip()
    if not cookie:
        return False
    email = str(secrets_store.get(_EMAIL) or "").strip() or _my_email()
    if not email:
        return False
    master, _err = _exchange(email, cookie)
    # Einmal-Cookie: nach dem Versuch ist er so oder so verbraucht.
    try:
        secrets_store.delete(_OAUTH)
    except Exception:
        pass
    if not master:
        return False
    _save_master(email, master)
    return True


def _client():
    """Angemeldeter Keep-Client (wirft _NeedLogin ohne Token)."""
    import gkeepapi

    master = str(secrets_store.get(_MASTER) or "").strip()
    email = str(secrets_store.get(_EMAIL) or "").strip()
    if not (master and email):
        raise _NeedLogin()
    key = email + "|" + master[-8:]
    if _CLIENT["keep"] is not None and _CLIENT["key"] == key:
        return _CLIENT["keep"]
    keep = gkeepapi.Keep()
    try:
        keep.authenticate(email, master, device_id=_android_id())
    except gkeepapi.exception.LoginException as exc:
        # Passwortwechsel o.ae.: der gespeicherte Master-Token ist tot. Liegt
        # ein frischer Cookie im Tresor (Feld in der App), jetzt einloesen.
        if _refresh_from_cookie():
            return _client()
        raise _NeedLogin() from exc
    _CLIENT.update({"keep": keep, "key": key})
    return keep


def _login_hint() -> str:
    return (
        "Fuer Google Keep fehlt noch die einmalige Anmeldung. Sag 'Keep "
        "anmelden' (action='login') - ich oeffne dann das Feld fuer den "
        "Google-Anmelde-Cookie (accounts.google.com/EmbeddedSetup -> Cookie "
        "oauth_token). Danach laeuft Keep ohne weitere Nachfrage."
    )


def _login(email: str = "", passwort: str = "", oauth_token: str = ""):
    """Einmalige Anmeldung -> Master-Token (``aas_et/...``).

    Google hat den Login mit App-Passwort fuer diesen Endpunkt abgeschaltet
    (BadAuthentication, seit 2025). Der Weg, der noch funktioniert:
    accounts.google.com/EmbeddedSetup oeffnen, anmelden, "Ich stimme zu",
    dann den Cookie ``oauth_token`` (beginnt mit ``oauth2_4/``) kopieren -
    und SOFORT einloesen, er ist nur einmal gueltig.
    """
    try:
        import gpsoauth
    except Exception as exc:
        return False, ("Der Keep-Client fehlt in dieser Installation (%s). "
                       "Bitte Jarvis neu bauen/installieren." % exc)

    mail = (str(email or "").strip()
            or str(secrets_store.get(_EMAIL) or "").strip()
            or _my_email())
    cookie = (str(oauth_token or "").strip()
              or str(secrets_store.get(_OAUTH) or "").strip())
    secret = (str(passwort or "").replace(" ", "").strip()
              or str(secrets_store.get(_PASSWORD) or "").replace(" ", "").strip())
    value = cookie or secret
    if not mail:
        return False, ("Ich kenne deine Google-Adresse nicht. Sag 'Keep "
                       "anmelden mit adresse@example.com'.")
    if not value:
        try:
            secrets_store.request(
                _OAUTH,
                label="Google-Anmelde-Cookie fuer Google Keep",
                hint=("accounts.google.com/EmbeddedSetup in Chrome/Edge "
                      "oeffnen, anmelden, 'Ich stimme zu' klicken (Seite "
                      "laedt ewig - das ist normal). Dann F12 -> "
                      "Application -> Cookies -> accounts.google.com -> "
                      "Zeile 'oauth_token' -> Wert kopieren (beginnt mit "
                      "oauth2_4/) und hier einfuegen. Nur einmal gueltig."),
                url="https://accounts.google.com/EmbeddedSetup",
            )
        except Exception:
            pass
        return False, (
            "Ich habe ein Feld fuer den Google-Anmelde-Cookie geoeffnet. "
            "Wichtig: Google nimmt fuer Keep keine App-Passwoerter mehr - "
            "noetig ist der Cookie 'oauth_token' von "
            "accounts.google.com/EmbeddedSetup (F12 -> Application -> "
            "Cookies -> accounts.google.com). Der Wert ist nur einmal "
            "gueltig, also direkt nach dem Kopieren einfuegen.")
    master, err = _exchange(mail, value)
    if not master:
        return False, (
            "Google hat die Anmeldung abgelehnt (%s). App-Passwoerter nimmt "
            "Google fuer Keep nicht mehr an. Nimm den Cookie 'oauth_token' "
            "von accounts.google.com/EmbeddedSetup (beginnt mit oauth2_4/) "
            "und fuege ihn direkt ein - er ist nur einmal gueltig."
            % (err or "unbekannt"))
    _save_master(mail, master)
    for name in (_OAUTH, _PASSWORD):
        try:
            secrets_store.delete(name)
        except Exception:
            pass
    _CLIENT.update({"keep": None, "key": ""})
    try:
        keep = _client()
        keep.sync()
        count = len([n for n in keep.all() if not n.deleted])
        return True, ("Google Keep ist verbunden (%s, %d Notiz(en)). Ich kann "
                      "jetzt Notizen anlegen und lesen." % (mail, count))
    except _NeedLogin:
        return False, ("Der Token wurde gespeichert, aber Keep lehnt ihn ab. "
                       "Bitte App-Passwort erneut eintragen.")
    except Exception as exc:
        return False, ("Angemeldet, aber der erste Abgleich schlug fehl: %s"
                       % exc)


# ---------------------------------------------------------------------------
def _title(note) -> str:
    try:
        value = str(note.title or "").strip()
    except Exception:
        value = ""
    return value or "(ohne Titel)"


def _stamp(note) -> str:
    try:
        when = note.timestamps.updated
        return when.astimezone().strftime("%d.%m.%Y %H:%M")
    except Exception:
        return ""


def _find(keep, wanted: str):
    """Notiz per ID oder Titel finden (Titel ohne Gross/Klein-Unterschied)."""
    wanted = str(wanted or "").strip()
    if not wanted:
        return None
    try:
        node = keep.get(wanted)
        if node is not None and not node.deleted:
            return node
    except Exception:
        pass
    needle = wanted.lower()
    for note in keep.all():
        if note.deleted:
            continue
        if _title(note).lower() == needle:
            return note
    for note in keep.all():
        if not note.deleted and needle in _title(note).lower():
            return note
    return None


def _create(keep, titel: str, inhalt: str):
    title = str(titel or "").strip() or "Notiz"
    text = str(inhalt or "").strip()
    note = keep.createNote(title, text)
    keep.sync()
    return True, ("Notiz '%s' ist in Google Keep angelegt%s."
                  % (title, (" (id %s)" % note.id) if note.id else ""))


def _list(keep, limit: int):
    notes = [n for n in keep.all() if not n.deleted and not n.archived]
    notes.sort(key=lambda n: getattr(n.timestamps, "updated", None) or 0,
               reverse=True)
    if not notes:
        return True, "In Google Keep liegen keine offenen Notizen."
    rows = []
    for note in notes[:max(1, min(50, int(limit or 10)))]:
        stamp = _stamp(note)
        rows.append("- %s%s" % (_title(note), (" (%s)" % stamp) if stamp else ""))
    return True, ("Notizen (%d):\n" % len(rows)) + "\n".join(rows)


def _search(keep, query: str):
    needle = str(query or "").strip().lower()
    if not needle:
        return False, "Wonach soll ich in Keep suchen?"
    hits = []
    for note in keep.all():
        if note.deleted:
            continue
        haystack = (_title(note) + " " + str(getattr(note, "text", "") or "")).lower()
        if needle in haystack:
            hits.append(note)
    if not hits:
        return True, "Keine Notiz enthaelt '%s'." % query
    rows = ["- %s (id %s)" % (_title(n), n.id) for n in hits[:20]]
    return True, ("Treffer (%d):\n" % len(rows)) + "\n".join(rows)


def _archive(keep, titel: str):
    note = _find(keep, titel)
    if note is None:
        return False, "Keine Notiz '%s' gefunden." % titel
    note.archived = True
    keep.sync()
    return True, "Notiz '%s' ist abgehakt (archiviert)." % _title(note)


def _delete(keep, titel: str):
    note = _find(keep, titel)
    if note is None:
        return False, "Keine Notiz '%s' gefunden." % titel
    title = _title(note)
    note.delete()
    keep.sync()
    return True, "Notiz '%s' ist aus Google Keep geloescht." % title


def _status():
    master = str(secrets_store.get(_MASTER) or "").strip()
    if not master:
        return False, _login_hint()
    try:
        keep = _client()
        keep.sync()
        count = len([n for n in keep.all() if not n.deleted])
        return True, ("Google Keep ist verbunden (%s, %d Notiz(en)). "
                      "action='erstellen', 'liste', 'suchen'."
                      % (secrets_store.get(_EMAIL), count))
    except _NeedLogin:
        return False, ("Google lehnt den gespeicherten Keep-Token ab - nach "
                       "einem Passwortwechsel ist er ungueltig. Sag 'Keep "
                       "anmelden', dann oeffne ich das Feld fuer den Cookie "
                       "oauth_token (accounts.google.com/EmbeddedSetup).")
    except Exception as exc:
        return False, "Google Keep antwortet nicht: %s" % exc


def run(action: str = "status", titel: str = "", inhalt: str = "",
        query: str = "", limit: int = 10, email: str = "",
        passwort: str = "", oauth_token: str = "", suche: str = ""):
    what = str(action or "status").strip().lower()
    if not str(query or "").strip():
        query = str(suche or "").strip()
    if what in ("login", "anmelden", "einloggen", "verbinden"):
        return _login(email, passwort, oauth_token)
    if what in ("status", "stand"):
        return _status()
    try:
        keep = _client()
    except _NeedLogin:
        return False, _login_hint()
    except Exception as exc:
        return False, "Google Keep ist nicht erreichbar: %s" % exc
    try:
        if what in ("erstellen", "anlegen", "notiz", "neu", "schreiben", "eintragen"):
            return _create(keep, titel, inhalt)
        if what in ("liste", "list", "notizen", "alle"):
            return _list(keep, limit)
        if what in ("suchen", "search", "finden"):
            return _search(keep, query or titel)
        if what in ("abhaken", "erledigt", "archivieren"):
            return _archive(keep, titel or query)
        if what in ("loeschen", "löschen", "delete", "entfernen"):
            return _delete(keep, titel or query)
    except Exception as exc:
        return False, "Keep-Aktion '%s' fehlgeschlagen: %s" % (what, exc)
    return False, ("Unbekannte Aktion '%s'. Erlaubt: status, login, erstellen, "
                   "liste, suchen, abhaken, loeschen." % what)
