"""Google-Konto: EIN Login fuer alle Google-Dienste.

Der Nerve-Faktor, den das hier abschafft: In der Google Cloud Console muss man
genau einmal einen OAuth-Client anlegen. Danach gilt eine Anmeldung fuer
Kalender, Tabellen, Gmail, Drive, Tasks und Kontakte - kein Console-Kram pro
App, kein zweiter Login.

Client-Typen und was sie duerfen:
* "Desktop app"  -> Browser-Login ueber 127.0.0.1, ALLE Scopes (empfohlen).
* "TVs and Limited Input devices" -> Geraetecode auf google.com/device, aber
  Google erlaubt dabei nur Kalender, Tabellen und Profil (Gmail/Drive/Tasks
  werden mit "Invalid device flow scope" abgelehnt).

Die Client-JSON aus der Console uebergibt man einfach als Pfad - ID und Secret
landen im Tresor, danach wird nie wieder etwas abgetippt.
"""
from jarvis import google_oauth as oauth

TOOL = {
    "name": "google_konto",
    "description": (
        "Zentraler Google-Zugang. action='status' sagt, ob Google verbunden "
        "ist und welche Rechte drin sind. action='login' meldet einmalig an - "
        "mit client_json=<Pfad zur Console-JSON> werden Client-ID/Secret "
        "automatisch uebernommen. Ein Login gilt fuer Kalender, Tabellen, "
        "Gmail, Drive, Tasks und Kontakte gleichzeitig."
    ),
    "parameters": {
        "action": {"type": "string", "description": "status | login"},
        "client_json": {
            "type": "string",
            "description": "Pfad zur heruntergeladenen OAuth-Client-JSON aus "
                           "der Google Cloud Console (action=login)",
        },
        "alle": {
            "type": "boolean",
            "description": "action=login: true = alle Dienste anfragen "
                           "(Standard), false = nur Kalender/Tabellen",
        },
    },
    "required": [],
    "tier": 2,
}


def run(action: str = "status", client_json: str = "", alle: bool = True):
    what = str(action or "status").strip().lower()
    if what in ("status", "stand"):
        text = oauth.status()
        scopes = oauth.granted_scopes()
        if oauth.client_kind() == "device" and scopes and len(scopes) <= 3:
            text += ("\nHinweis: Der Geraete-Client darf nur Kalender/Tabellen/"
                     "Profil. Fuer Gmail, Drive, Tasks und Kontakte einmalig "
                     "einen Client vom Typ 'Desktop app' anlegen und dessen "
                     "JSON hier uebergeben - danach laeuft alles ueber eine "
                     "Anmeldung.")
        return True, text
    if what in ("login", "anmelden", "einloggen"):
        scopes = oauth.SCOPES_FULL if alle else oauth.SCOPES_DEVICE
        return oauth.login(scopes=scopes, client_json=client_json)
    return False, ("Unbekannte Aktion '%s'. Erlaubt: status, login." % what)
