"""Beispiel-Werkzeug aus der Werkstatt: Schlagzeilen von Google News.

Beweis, dass Jarvis fehlende Faehigkeiten selbst bauen kann: reines RSS ueber
https://news.google.com, kein API-Key, keine Registrierung. Dieses Werkzeug
dient gleichzeitig als Vorlage (TOOL-Dict + run()).
"""
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

TOOL = {
    "name": "google_news",
    "description": (
        "Sucht aktuelle Schlagzeilen bei Google News zu einem Begriff "
        "(query), z.B. 'Spuelmaschine', 'Nvidia', 'Wetterlage'. Ohne Key."
    ),
    "parameters": {
        "query": {"type": "string", "description": "Suchbegriff"},
        "anzahl": {"type": "integer", "description": "Wie viele Treffer (1-10, Standard 5)"},
    },
    "required": ["query"],
    "tier": 1,
}


def run(query: str, anzahl: int = 5):
    anzahl = max(1, min(10, int(anzahl or 5)))
    url = ("https://news.google.com/rss/search?q=" + urllib.parse.quote(str(query))
           + "&hl=de&gl=DE&ceid=DE:de")
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            raw = resp.read()
    except Exception as exc:
        return False, f"Google News nicht erreichbar: {exc}"
    try:
        root = ET.fromstring(raw)
    except ET.ParseError as exc:
        return False, f"Antwort nicht lesbar: {exc}"
    items = root.findall(".//item")[:anzahl]
    if not items:
        return False, f"Keine Treffer fuer '{query}'."
    lines = []
    for item in items:
        title = (item.findtext("title") or "").strip()
        pub = (item.findtext("pubDate") or "").strip()
        link = (item.findtext("link") or "").strip()
        line = "- " + title
        if pub:
            line += f" ({pub})"
        if link:
            line += f"\n  {link}"
        lines.append(line)
    return True, "\n".join(lines)
