"""Prueft die Cloud-Konfiguration ohne den Key offenzulegen.

Aufruf:
    venv\\Scripts\\python.exe -m tests.check_cloud
"""
from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

CONFIG = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "dist", "Jarvis", "JarvisData", "data", "config.json",
)

# Kandidaten: so baut Jarvis die URL (Basis + /models und + /chat/completions).
CANDIDATES = [
    "https://generativelanguage.googleapis.com",
    "https://generativelanguage.googleapis.com/v1beta/openai",
    "https://generativelanguage.googleapis.com/v1beta",
]


def _probe(url: str, key: str) -> str:
    request = urllib.request.Request(
        url, headers={"Authorization": "Bearer " + key})
    try:
        with urllib.request.urlopen(request, timeout=25) as response:
            payload = json.load(response)
            names = [m.get("id", "?") for m in payload.get("data", [])]
            return f"HTTP {response.status}  OK  Modelle: {', '.join(names[:6])}"
    except urllib.error.HTTPError as exc:
        body = ""
        try:
            body = exc.read().decode("utf-8", "replace")[:200]
        except Exception:
            pass
        return f"HTTP {exc.code} {exc.reason}  {body}"
    except Exception as exc:
        return f"FEHLER {type(exc).__name__}: {exc}"


def main() -> int:
    if not os.path.isfile(CONFIG):
        print("Config nicht gefunden:", CONFIG)
        return 1
    with open(CONFIG, encoding="utf-8") as fh:
        config = json.load(fh)
    key = (config.get("api_key") or "").strip()
    if not key:
        print("Kein API-Key hinterlegt.")
        return 1

    # Nur Form erkennen, nie den Schluessel selbst ausgeben.
    print(f"Key vorhanden: {len(key)} Zeichen, Prefix '{key[:4]}...'")
    if not key.startswith("AIza"):
        print("HINWEIS: Google-API-Keys beginnen normalerweise mit 'AIza'.")
        print("         Dieser Schluessel hat ein anderes Format - das koennte")
        print("         die Ursache sein, nicht die URL.")
    print()

    for base in CANDIDATES:
        print(f"{base}/models")
        print(f"  -> {_probe(base.rstrip('/') + '/models', key)}")
        print()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
