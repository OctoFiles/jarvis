"""Webinfo: Wetter und Wikipedia-Zusammenfassungen - komplett ohne API-Key.

Nutzt oeffentliche, keylose Endpunkte (wttr.in, Wikipedia REST-API).
"""
from __future__ import annotations

import urllib.parse
from typing import Tuple

import requests

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Jarvis/1.0",
}
TIMEOUT = 8


def weather(city: str) -> Tuple[bool, str]:
    """Aktuelles Wetter fuer eine Stadt (wttr.in, keyless)."""
    c = str(city or "").strip()
    if not c:
        return False, "Keine Stadt angegeben, z.B. 'wetter berlin'."
    try:
        url = f"https://wttr.in/{urllib.parse.quote(c)}?format=3"
        response = requests.get(url, headers=HEADERS, timeout=TIMEOUT)
        response.raise_for_status()
        text = response.text.strip()
        low = text.lower()
        # wttr.in antwortet auch bei Tippfehlern mit HTTP 200 und einem Text.
        if not text or "unknown location" in low or low.startswith("<"):
            return False, f"Stadt '{c}' nicht gefunden. Versuch es mit einem anderen Namen."
        return True, text
    except Exception as exc:  # noqa: BLE001
        return False, f"Wetter nicht verfuegbar: {exc}"


def wiki_summary(query: str) -> Tuple[bool, str]:
    """Kurze Wikipedia-Zusammenfassung zu einem Suchbegriff (deutsch)."""
    q = str(query or "").strip()
    if not q:
        return False, "Kein Suchbegriff angegeben."
    try:
        search = requests.get(
            "https://de.wikipedia.org/w/api.php",
            params={"action": "query", "list": "search",
                    "srsearch": q, "format": "json", "srlimit": 1},
            headers=HEADERS, timeout=TIMEOUT,
        )
        search.raise_for_status()
        hits = search.json().get("query", {}).get("search", [])
        title = hits[0]["title"] if hits else q
        summary = requests.get(
            f"https://de.wikipedia.org/api/rest_v1/page/summary/"
            f"{urllib.parse.quote(title, safe='')}",
            headers=HEADERS, timeout=TIMEOUT,
        )
        summary.raise_for_status()
        data = summary.json()
        text = data.get("extract") or "(keine Zusammenfassung verfuegbar)"
        return True, f"{data.get('title', title)}:\n{text}"
    except Exception as exc:  # noqa: BLE001
        return False, f"Wikipedia nicht verfuegbar: {exc}"
