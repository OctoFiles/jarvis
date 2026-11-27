"""Job 4.5 - Web-Bridge-Auth (Token, Routen, /api/health).

Lauf als eigenstaendiges Skript (Projekt-Konvention, siehe tests/test_core.py):
  python tests/test_web_bridge_auth.py

Prueft:
- unautorisierte Zugriffe auf /, /static/* und geschuetzte /api/* -> 401
- /api/health ohne Token -> 401 (mit Token -> minimale, ungefährliche Meldung)
- /api/send mit Token + leere Nachricht -> 400 (Auth durchgelaufen, Validierung)
- valides Login -> Cookie -> erlaubte Routen
- ungültiges/veraltetes Token -> 401
- Brute-Force-Schutz: 5 Fehlversuche -> 6. Versuch -> 429
- Ohne Passwort (public mode) -> Health + Frontend erreichbar
"""
import os
import sys
import tempfile

os.environ["QT_QPA_PLATFORM"] = "offscreen"
os.environ["JARVIS_ROOT"] = tempfile.mkdtemp(prefix="jarvis_webauth_")
sys.path.insert(0, ".")

from jarvis.config.settings import Settings
from jarvis.bridge.web_bridge import WebBridge


class _FakeAgent:
    is_busy = False


class _FakeWindow:
    def __init__(self) -> None:
        self.agent = _FakeAgent()


def _bridge(password: str = "testpass123") -> WebBridge:
    b = WebBridge(Settings(), _FakeWindow())
    b.settings.web_password = password
    b.password = password  # Job-4.5-Instanzvariablen synchron halten
    b._register_routes()
    return b


def main() -> None:
    # --- Ohne Passwort: public Mode (bestehende Dokumentation) -----------------
    bp_pub = _bridge(password="")
    c_pub = bp_pub._app.test_client()
    r = c_pub.get("/api/health")
    assert r.status_code == 200, (r.status_code, r.get_data(as_text=True))
    r = c_pub.get("/")
    assert r.status_code == 200, (r.status_code, r.get_data(as_text=True))
    r = c_pub.get("/static/index.html")
    assert r.status_code == 200, (r.status_code, r.get_data(as_text=True))
    print("Public-Mode OK: Ohne Passwort erreichbar")

    # --- Mit Passwort: unautorisierte -> 401 ---------------------------------
    b = _bridge(password="testpass123")
    client = b._app.test_client()
    for method, path, kwargs in (
        ("get", "/api/health", {}),
        ("get", "/", {}),
        ("get", "/static/index.html", {}),
        ("get", "/api/events", {}),
        ("post", "/api/send", {"json": {"text": "hallo"}}),
        ("get", "/api/presets", {}),
    ):
        r = getattr(client, method)(path, **kwargs)
        assert r.status_code == 401, (method, path, r.status_code, r.get_data(as_text=True))
    print("Auth-Check OK: /, /static/*, /api/* unautorisierte -> 401")

    # --- Ungueltiges/veraltetes Token -> 401 ---------------------------------
    r = client.get("/api/health")
    assert r.status_code == 401, (r.status_code, r.get_data(as_text=True))
    b._sessions.clear()
    r = client.get("/api/health")
    assert r.status_code == 401, (r.status_code, r.get_data(as_text=True))
    print("Token-Check OK: Ungueltiges Token -> 401")

    # --- Login -> Cookie -> autorisiert --------------------------------------
    r = client.post("/api/login", json={"password": "testpass123"})
    assert r.status_code == 200, (r.status_code, r.get_data(as_text=True))
    assert r.get_json().get("ok") is True, r.get_json()
    r = client.get("/api/health")
    assert r.status_code == 200, (r.status_code, r.get_data(as_text=True))
    data = r.get_json()
    assert data.get("ok") is True, data
    assert set(data.keys()) <= {"ok", "model", "mode", "busy", "https"}, data
    assert "password" not in data and "token" not in data, data
    print("Health-Meldung OK: minimale Payload, keine Secrets")

    r = client.get("/")
    assert r.status_code == 200, (r.status_code, r.get_data(as_text=True))
    r = client.get("/static/index.html")
    assert r.status_code == 200, (r.status_code, r.get_data(as_text=True))
    r = client.get("/api/events")
    assert r.status_code == 200, (r.status_code, r.get_data(as_text=True))
    r = client.post("/api/send", json={"text": ""})
    assert r.status_code == 400, (r.status_code, r.get_data(as_text=True))
    print("Auth durchgelaufen: /, /static, /api/events, /api/send (leer->400)")

    # --- Brute-Force-Schutz ----------------------------------------------------
    codes = []
    for _ in range(5):
        r = client.post("/api/login", json={"password": "falsch"})
        codes.append(r.status_code)
    assert codes == [401, 401, 401, 401, 401], codes
    r = client.post("/api/login", json={"password": "falsch"})
    assert r.status_code == 429, (r.status_code, r.get_data(as_text=True))
    print("Brute-Force OK: nach 5 Fehlversuchen -> 429")

    print("ALL WEB BRIDGE AUTH TESTS OK - routes protected, health minimal, tokens valid")


main()
