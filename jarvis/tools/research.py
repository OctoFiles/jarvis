"""Web-Recherche: echte Suchergebnisse (Titel, URL, Kurztext) zurueckgeben.

Primaerquelle: Bing-Suche (HTML, kein API-Key noetig). Fallback: Wikipedia.
Im Gegensatz zu web_search (oeffnet nur den Browser) liefert dieses Tool
die Treffer DIREKT an den Assistenten. Keine externen Abhaengigkeiten.
"""
from __future__ import annotations

import html as _html
import re
import urllib.parse
from typing import List, Tuple

import requests

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/120.0 Safari/537.36",
    "Accept-Language": "de-DE,de;q=0.9",
}
TIMEOUT = 8


def _clean(segment: str) -> str:
    return _html.unescape(re.sub(r"<[^>]+>", "", segment or "")).replace("&amp;", "&").strip()


def _bing_search(query: str, max_results: int) -> List[Tuple[str, str, str]]:
    """Bing-HTML-Suche -> [(Titel, URL, Snippet)]."""
    resp = requests.get(
        "https://www.bing.com/search",
        params={"q": query, "setlang": "de"},
        headers=HEADERS, timeout=TIMEOUT,
    )
    resp.raise_for_status()
    blocks = re.findall(r'<li class="b_algo".*?</li>', resp.text, re.DOTALL)
    results: List[Tuple[str, str, str]] = []
    for block in blocks[:max_results]:
        title_m = re.search(r'<h2[^>]*><a[^>]*>(.*?)</a>', block, re.DOTALL)
        url_m = re.search(r'<h2[^>]*><a[^>]*href="([^"]+)"', block)
        cite_m = re.search(r'<cite[^>]*>(.*?)</cite>', block, re.DOTALL)
        snip_m = re.findall(r'<p[^>]*>(.*?)</p>', block, re.DOTALL)
        title = _clean(title_m.group(1)) if title_m else ""
        url = ""
        if url_m:
            url = _html.unescape(url_m.group(1))
        elif cite_m:
            cand = _clean(cite_m.group(1))
            if cand.startswith(("http://", "https://")):
                url = cand
        snippet = _clean(snip_m[0]) if snip_m else ""
        if title and url:
            results.append((title, url, snippet))
    return results


def _wiki_fallback(query: str) -> List[Tuple[str, str, str]]:
    search = requests.get(
        "https://de.wikipedia.org/w/api.php",
        params={"action": "query", "list": "search",
                "srsearch": query, "format": "json", "srlimit": 4},
        headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) JarvisAssistant/1.0 "
                               "(Forschungsprojekt; Kontakt: local@jarvis.local)"},
        timeout=TIMEOUT,
    )
    search.raise_for_status()
    hits = search.json().get("query", {}).get("search", [])
    out = []
    for hit in hits:
        title = hit.get("title", "")
        if not title:
            continue
        wiki_url = "https://de.wikipedia.org/wiki/" + urllib.parse.quote(title.replace(" ", "_"))
        snippet = _html.unescape(re.sub(r"<[^>]+>", "", hit.get("snippet", "")))
        out.append((title, wiki_url, snippet))
    return out


def research(query: str, max_results: int = 5) -> Tuple[bool, str]:
    """Recherchiert ein Thema im Internet und gibt Treffer (Titel+URL+Kurztext) zurueck."""
    q = str(query or "").strip()
    if not q:
        return False, "Kein Suchbegriff angegeben."
    max_results = max(1, min(int(max_results), 10))
    errors = []
    try:
        results = _bing_search(q, max_results)
        if results:
            lines = [f"Treffer zu '{q}':"]
            for i, (title, url, snippet) in enumerate(results, 1):
                extra = f" - {snippet}" if snippet else ""
                lines.append(f"{i}. {title} | {url}{extra}")
            return True, "\n".join(lines[1:][:max_results])
        errors.append("Bing lieferte keine Treffer")
    except Exception as exc:  # noqa: BLE001
        errors.append(f"Bing: {exc}")
    try:
        fallback = _wiki_fallback(q)
        if fallback:
            lines = [f"Wikipedia-Treffer zu '{q}':"]
            for i, (title, url, snippet) in enumerate(fallback, 1):
                extra = f" - {snippet}" if snippet else ""
                lines.append(f"{i}. {title} | {url}{extra}")
            return True, "\n".join(lines[1:][:max_results])
        errors.append("Wikipedia lieferte keine Treffer")
    except Exception as exc:  # noqa: BLE001
        errors.append(f"Wikipedia: {exc}")
    return False, f"Recherche nicht verfuegbar: {', '.join(errors)}"