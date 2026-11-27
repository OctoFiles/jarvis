"""Setzt die Gemini-Cloud-Konfiguration in beiden Config-Dateien.

Ersetzt das fehlerhafte Set-Content, das einen BOM schreibt (den
json.load dann ablehnt). Schreibt UTF-8 ohne BOM und uebertraegt nur die
betroffenen Felder - der API-Key wird aus der jeweils anderen Quelle
uebernommen, nie neu erfunden.

    venv\\Scripts\\python.exe -m tests.fix_cloud_config
"""
from __future__ import annotations

import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# Von Google dokumentierte OpenAI-kompatible Basis. Jarvis haengt
# /models bzw. /chat/completions an - ohne /v1beta/openai gibt es 404.
BASE_URL = "https://generativelanguage.googleapis.com/v1beta/openai"
# "-latest" zeigt immer auf das aktuell verfuegbare Flash-Modell und ist
# damit deutlich stabiler als eine feste Version, die Google zeitweise
# ueberlastet zurueckgibt (HTTP 503).
MODEL = "gemini-flash-latest"

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEV_CONFIG = os.path.join(ROOT, "JarvisData", "data", "config.json")
DIST_CONFIG = os.path.join(
    ROOT, "dist", "Jarvis", "JarvisData", "data", "config.json")


def _read(path: str) -> dict | None:
    """Liest eine Config; fehlt sie, wird eine leere Struktur geliefert."""
    if not os.path.isfile(path):
        return None
    # utf-8-sig faengt sowohl BOM als auch normale UTF-8-Dateien ab.
    try:
        with open(path, encoding="utf-8-sig") as fh:
            return json.load(fh)
    except (OSError, ValueError) as exc:
        print(f"  Warnung: {path} nicht lesbar ({exc}) - wird neu angelegt")
        return None


def _write(path: str, config: dict) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    # Ohne BOM schreiben: json.load erwartet genau das, und ein BOM zeigt
    # sich beim Start nur als kryptischer Parse-Fehler.
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        json.dump(config, fh, indent=2, ensure_ascii=False)
    print(f"  ok: {path}")


def main() -> int:
    # Key zuerst sichern: er darf beim Anlegen einer fehlenden Datei
    # nicht verloren gehen, weil genau das die Arbeit zunichtet macht.
    key = ""
    for source in (DIST_CONFIG, DEV_CONFIG):
        existing = _read(source)
        if existing and (existing.get("api_key") or "").strip():
            key = existing["api_key"].strip()
            print(f"Key aus {os.path.basename(os.path.dirname(os.path.dirname(source)))} uebernommen")
            break
    if not key:
        print("Kein API-Key gefunden - Jarvis startet lokal, Cloud bleibt aus.")

    print("\nGemini-Konfiguration setzen:")
    for path in (DEV_CONFIG, DIST_CONFIG):
        config = _read(path) or {}
        config["api_base_url"] = BASE_URL
        config["model_name"] = MODEL
        if key:
            config["api_key"] = key
        _write(path, config)

    print(f"\nModell: {MODEL}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
