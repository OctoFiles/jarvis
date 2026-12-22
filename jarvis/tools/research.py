"""Web-Recherche: echte Suchergebnisse aus serioesen Quellen.

Primaerquellen: Wikipedia (de/en) und Bing-Suche (HTML, kein API-Key).
Treffer von Behoerden, Wissenschaft, oeffentlich-rechtlichen Nachrichten und
etablierten Fachmedien werden bevorzugt; unbekannte Quellen nur als Luecken-
fueller und klar gekennzeichnet. Zusaetzlich werden kurze Auszuege aus den
besten zwei serioesen Seiten geladen. Keine externen Abhaengigkeiten.
"""
from __future__ import annotations

import base64
import concurrent.futures
import datetime
import html as _html
import re
import urllib.parse
from typing import Dict, List, Optional, Tuple

import requests

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  " (KHTML, like Gecko) Chrome/120.0 Safari/537.36",
    "Accept-Language": "de-DE,de;q=0.9",
}
WIKI_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                  "JarvisAssistant/1.0 (Forschungsprojekt; Kontakt: local@jarvis.local)"
}
TIMEOUT = 8
EXCERPT_TIMEOUT = (2.5, 5.0)
MAX_SOURCE_CHARS = 3200

# Serioese Quellen: Stufe 1 = Behoerden, Wissenschaft, oeffentlich-rechtliche
# Nachrichten, Nachrichtenagenturen; Stufe 2 = etablierte Medien/Fachpresse.
TRUSTED_DOMAINS_TIER1 = frozenset({
    # Behoerden, Recht, Statistik, Verbraucherschutz
    "bund.de", "bundesregierung.de", "gesetze-im-internet.de", "europa.eu",
    "destatis.de", "rki.de", "who.int", "un.org", "verbraucherzentrale.de",
    "test.de", "bundesbank.de", "bafin.de", "bundesnetzagentur.de",
    "gesundheitsinformation.de", "aerzteblatt.de", "bfarm.de",
    # Wissenschaft
    "spektrum.de", "quarks.de", "mpg.de", "fraunhofer.de", "helmholtz.de",
    "nature.com", "science.org", "arxiv.org", "pubmed.ncbi.nlm.nih.gov",
    # Nachrichten (oeffentlich-rechtlich / Agenturen)
    "tagesschau.de", "zdfheute.de", "heute.de", "deutschlandfunk.de",
    "br.de", "wdr.de", "ndr.de", "swr.de", "hr.de", "rbb24.de", "mdr.de",
    "reuters.com", "apnews.com", "dpa.com", "bbc.com", "bbc.co.uk",
})
TRUSTED_DOMAINS_TIER2 = frozenset({
    "spiegel.de", "zeit.de", "faz.net", "sueddeutsche.de", "ntv.de",
    "stern.de", "handelsblatt.com", "heise.de", "golem.de",
    "computerbase.de", "kicker.de", "sportschau.de", "wirtschaftswoche.de",
})
WIKI_DOMAINS = ("wikipedia.org",)


def _clean(segment: str) -> str:
    # Erst Tags entfernen, dann Entities aufloesen: sonst wird aus
    # ``&lt;b&gt;`` ein Tag und der Text verschwindet.
    return _html.unescape(re.sub(r"<[^>]+>", "", segment or "")).strip()


def _host(url: str) -> str:
    try:
        return (urllib.parse.urlparse(str(url or "")).hostname or "").lower()
    except Exception:
        return ""


def _matches_domain(host: str, domains) -> bool:
    if not host:
        return False
    for domain in domains:
        if host == domain or host.endswith("." + domain):
            return True
    return False


def trust_tier(url: str) -> int:
    """Vertrauensstufe einer URL: 1 = sehr serioes, 2 = etabliert, 9 = unbekannt."""
    host = _host(url)
    if _matches_domain(host, TRUSTED_DOMAINS_TIER1):
        return 1
    if _matches_domain(host, TRUSTED_DOMAINS_TIER2):
        return 2
    if _matches_domain(host, WIKI_DOMAINS):
        return 2
    return 9


def is_trusted(url: str) -> bool:
    return trust_tier(url) <= 2


def source_label(url: str) -> str:
    """Kurzer Quellenname fuer die Anzeige (z. B. tagesschau.de)."""
    host = _host(url)
    return host[4:] if host.startswith("www.") else host or "Quelle"


def _unwrap_bing_url(url: str) -> str:
    """Bing-Tracking-Link (``/ck/a?...&u=a1<base64>``) auf die Ziel-URL bringen.

    Bing liefert in den Suchergebnissen fast nur solche Weiterleitungen.
    Ungekuerzt sind sie hunderte Zeichen lang und laufen ab - fuer den
    Assistenten unbrauchbar. Das Ziel steckt base64-kodiert im Parameter ``u``.
    """
    url = _html.unescape(str(url or "").strip())
    try:
        parsed = urllib.parse.urlparse(url)
        if "bing.com" not in parsed.netloc.lower() or "/ck/a" not in parsed.path:
            return url
        target = urllib.parse.parse_qs(parsed.query).get("u", [""])[0]
        if target.startswith("a1"):
            target = target[2:]
        target += "=" * (-len(target) % 4)
        decoded = base64.urlsafe_b64decode(target.encode("ascii")).decode("utf-8", "replace")
        if decoded.startswith(("http://", "https://")):
            return decoded
    except Exception:
        pass
    return url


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
            url = _unwrap_bing_url(url_m.group(1))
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
        headers=WIKI_HEADERS,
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


def _wiki_lookup(query: str, max_chars: int = 650) -> Tuple[str, str, str]:
    """Wikipedia-Zusammenfassung (deutsch, sonst englisch) -> (Titel, URL, Text)."""
    for lang in ("de", "en"):
        try:
            search = requests.get(
                f"https://{lang}.wikipedia.org/w/api.php",
                params={"action": "query", "list": "search",
                        "srsearch": query, "format": "json", "srlimit": 1},
                headers=WIKI_HEADERS, timeout=TIMEOUT,
            )
            search.raise_for_status()
            hits = search.json().get("query", {}).get("search", [])
            if not hits:
                continue
            title = hits[0].get("title", "")
            if not title:
                continue
            summary = requests.get(
                f"https://{lang}.wikipedia.org/api/rest_v1/page/summary/"
                f"{urllib.parse.quote(title, safe='')}",
                headers=WIKI_HEADERS, timeout=TIMEOUT,
            )
            summary.raise_for_status()
            data = summary.json()
            extract = str(data.get("extract") or "").strip()
            if not extract:
                continue
            page_url = str(
                (data.get("content_urls") or {}).get("desktop", {}).get("page")
                or f"https://{lang}.wikipedia.org/wiki/"
                   + urllib.parse.quote(title.replace(" ", "_"), safe="")
            )
            return (str(data.get("title") or title), page_url, extract[:max_chars])
        except Exception:
            continue
    return ("", "", "")


def _fetch_excerpt(url: str, max_chars: int = 650,
                   keywords: Optional[List[str]] = None) -> str:
    """Liest einen kurzen, informativeren Auszug aus einer Webseite.

    Zeilen mit Suchbegriffen werden bevorzugt; Navigation und Aufzaehlungen
    (z. B. Menuepunkte) fallen weg.
    """
    try:
        response = requests.get(url, headers=HEADERS, timeout=EXCERPT_TIMEOUT, stream=True)
        raiser = getattr(response, "raise_for_status", None)
        if callable(raiser):
            raiser()
        raw = b""
        try:
            for chunk in response.iter_content(chunk_size=16384):
                if not chunk:
                    continue
                if isinstance(chunk, str):
                    chunk = chunk.encode("utf-8", "replace")
                raw += chunk
                if len(raw) >= 350_000:
                    break
        except Exception:
            raw = b""
        if raw:
            encoding = str(getattr(response, "encoding", "") or "utf-8")
            try:
                markup = raw.decode(encoding, errors="replace")
            except LookupError:
                markup = raw.decode("utf-8", errors="replace")
        else:
            markup = str(getattr(response, "text", "") or "")
        if not markup.strip():
            return ""
        from jarvis.tools import web_fetch
        text = web_fetch._html_to_text(markup)
    except Exception:
        return ""
    terms = [str(term).strip().lower() for term in (keywords or [])
             if len(str(term).strip()) >= 4]
    matching: List[str] = []
    neutral: List[str] = []
    for line in str(text or "").splitlines():
        part = re.sub(r"\s+", " ", line).strip()
        if len(part) < 70:
            continue
        if part.startswith(("* ", "- ", "• ")):
            continue
        if re.match(
            r"^(?:Cookie|Wir verwenden|W(?:ä|ae)hlen Sie|Zum Inhalt|Men(?:ü|ue)|"
            r"Navigation|Startseite|Anmelden|Registrieren|Newsletter|Datenschutz|"
            r"Impressum|Bundesland)\b",
            part, re.IGNORECASE,
        ):
            continue
        if terms and any(term in part.lower() for term in terms):
            matching.append(part)
        elif len(part) >= 120:
            neutral.append(part)
    lines = matching if matching else neutral
    chosen: List[str] = []
    for part in lines:
        chosen.append(part)
        if len(" ".join(chosen)) >= max_chars:
            break
    return " ".join(chosen).strip()[:max_chars]


# --- Anfrage fuer die Suche bereinigen -------------------------------------
_GREETING_RE = re.compile(
    r"^\s*(?:(?:hey\s+)?jarvis[,:\s]+|(?:bitte|mal)\s+)+", re.IGNORECASE
)
_LEAD_CLEAN_PATTERNS = (
    r"recherchier\w*\s*(?:bitte\s+|mal\s+)?(?:dich\s+)?(?:über|ueber|zu|nach)?",
    r"informier\w*(?:\s+dich)?\s*(?:bitte\s+|mal\s+)?(?:über|ueber|zu|nach)?",
    r"finde\s+(?:bitte\s+|mal\s+)?heraus\s*,?\s*(?:was\s+es\s+(?:mit|zu)\s+)?",
    r"erz(?:ä|ae)hl(?:e)?\s+mir\s+(?:bitte\s+|mal\s+)?(?:etwas\s+|mehr\s+|alles\s+)?(?:über|ueber|von|zu)?",
    r"erkl(?:ä|ae)r(?:e|st)?\s+mir\s+(?:bitte\s+|mal\s+)?(?:etwas\s+|mehr\s+|alles\s+)?(?:über|ueber|von|zu)?",
    r"was\s+(?:wei(?:ß|ss)t\s+du|weisst\s+du)\s*(?:über|ueber|von)?",
    r"was\s+gibt\s+es\s+(?:zu|über|ueber)\s*",
    r"was\s+h(?:ä|ae)ltst\s+du\s+von\s*",
    r"was\s+(?:ist|sind|bedeutet|war|waren)\s*",
    r"wer\s+(?:ist|war|waren|sind)\s*",
    r"wie\s+(?:funktioniert|funktionieren|entsteht|entstehen|hei(?:ß|ss)t|hie(?:ß|ss))\s*",
    r"wie\s+(?:viel|viele|hoch|gro(?:ß|ss)|lang|alt|stark|schnell|oft|weit)\s*",
    r"(?:warum|wieso|weshalb|wann|wohin|woher|wo)\s*",
    r"welche[rmn]?\s+|welches\s+",
    r"gibt\s+es\s*",
    r"stimmt\s+es,?\s+dass\s+",
    r"(?:kann\s+man|kann\s+ich)\s*",
    r"what\s+(?:is|are|was)\s*",
    r"who\s+(?:is|was)\s*",
    r"why\s+",
    r"how\s+(?:does|do|is)\s*",
    r"when\s+",
    r"where\s+",
)
_HELPER_RE = re.compile(
    r"^(?:ist|sind|war|waren|wurde|wurden|hat|haben|kann|k(?:ö|oe)nnen|man|ich|"
    r"die|der|das|den|dem|ein|eine|einen|einem|einer|eines|"
    r"the|a|an)\s+",
    re.IGNORECASE,
)
_SUFFIX_RE = re.compile(
    r"\s+(?:zu\s+wissen|zu\s+erz(?:ä|ae)hlen|zu\s+sagen|alles)$", re.IGNORECASE
)


def clean_search_query(query: str) -> str:
    """Macht aus einer Frage einen guten Suchbegriff.

    Beispiele: "Was ist ein Quantencomputer?" -> "Quantencomputer";
    "Wer war Albert Einstein?" -> "Albert Einstein".
    """
    original = str(query or "").strip()
    q = re.sub(r"\s+", " ", original).strip(" \t\r\n?!.,;:-")
    if not q:
        return ""
    q = _GREETING_RE.sub("", q).strip(" ,;:-")
    for _ in range(6):
        before = q
        for pattern in _LEAD_CLEAN_PATTERNS:
            new = re.sub(r"^(?:" + pattern + r")", "", q, count=1,
                         flags=re.IGNORECASE).strip(" ,;:-")
            if new != q:
                q = new
                break
        q = _HELPER_RE.sub("", q).strip(" ,;:-")
        if q == before:
            break
    q = _SUFFIX_RE.sub("", q).strip(" ,;:-?!.")
    q = re.sub(r"^(?:bitte|mal|doch|kurz|schnell|eigentlich|genau)\s+", "",
               q, flags=re.IGNORECASE).strip()
    if not q:
        return re.sub(r"\s+", " ", original).strip(" ?!.")
    return " ".join(q.split()[:14])


def _pick_sources(
    results: List[Tuple[str, str, str]], max_results: int
) -> List[Tuple[Tuple[str, str, str], bool]]:
    """Waehlt Treffer: serioese Quellen zuerst, hoechstens 2 pro Domain."""
    max_results = max(1, min(int(max_results or 5), 8))
    seen_urls = set()
    per_domain: Dict[str, int] = {}
    picked: List[Tuple[Tuple[str, str, str], bool]] = []

    def add(item: Tuple[str, str, str], trusted: bool) -> None:
        url = item[1]
        if not url or url in seen_urls:
            return
        domain = _host(url)
        if per_domain.get(domain, 0) >= 2:
            return
        seen_urls.add(url)
        per_domain[domain] = per_domain.get(domain, 0) + 1
        picked.append((item, trusted))

    # Serioese Treffer (Stufe 1 und 2) nach Rang sortieren.
    trusted_results = []
    for item in results:
        if _matches_domain(_host(item[1]), WIKI_DOMAINS):
            continue
        tier = trust_tier(item[1])
        if tier <= 2:
            trusted_results.append((tier, item))
    for _tier, item in sorted(trusted_results, key=lambda pair: pair[0]):
        add(item, True)
        if len(picked) >= max_results:
            break
    # Zu wenige serioese Treffer: nur so viele unbekannte Quellen ergaenzen,
    # dass drei Quellen zusammenkommen - und diese klar kennzeichnen.
    if len(picked) < 3:
        for item in results:
            if len(picked) >= min(max_results, 3):
                break
            if _matches_domain(_host(item[1]), WIKI_DOMAINS):
                continue
            if trust_tier(item[1]) > 2:
                add(item, False)
    return picked


def _caption(trusted: bool, url: str) -> str:
    label = source_label(url)
    return label if trusted else f"{label} (weitere Quelle, nicht als serioes geprueft)"


def reputable_research(
    query: str, max_results: int = 5, include_excerpts: bool = True
) -> Tuple[bool, str]:
    """Recherchiert ein Thema in serioesen Quellen.

    Liefert Wikipedia-Zusammenfassung, priorisierte Web-Treffer und kurze
    Auszuege aus den besten zwei serioesen Seiten. Rueckgabe: (ok, text).
    """
    raw_q = str(query or "").strip()
    if not raw_q:
        return False, "Kein Suchbegriff angegeben."
    try:
        max_results = int(max_results)
    except (TypeError, ValueError):
        max_results = 5
    max_results = max(1, min(max_results, 8))
    search_q = clean_search_query(raw_q) or raw_q
    errors: List[str] = []
    wiki = ("", "", "")
    bing_results: List[Tuple[str, str, str]] = []
    try:
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            f_wiki = pool.submit(_wiki_lookup, search_q)
            f_bing = pool.submit(_bing_search, search_q, 10)
            try:
                wiki = f_wiki.result(timeout=12) or ("", "", "")
            except Exception as exc:  # noqa: BLE001
                errors.append(f"Wikipedia: {exc}")
            try:
                bing_results = f_bing.result(timeout=12) or []
            except Exception as exc:  # noqa: BLE001
                errors.append(f"Bing: {exc}")
    except Exception as exc:  # noqa: BLE001
        errors.append(str(exc))

    if not bing_results:
        try:
            fallback = _wiki_fallback(search_q)
            if fallback:
                bing_results = fallback
        except Exception as exc:  # noqa: BLE001
            errors.append(f"Wikipedia-Suche: {exc}")

    picked = _pick_sources(bing_results, max_results)
    if not wiki[2] and not picked:
        detail = ", ".join(errors) if errors else "keine Treffer"
        return False, f"Recherche nicht verfuegbar: {detail}"

    excerpts: Dict[str, str] = {}
    if include_excerpts:
        excerpt_urls = [item[1] for item, trusted in picked if trusted][:2]
        if excerpt_urls:
            keywords = [tok for tok in re.findall(
                r"[A-Za-z\u00c4\u00d6\u00dc\u00e4\u00f6\u00fc\u00df0-9]{4,}", search_q)
                if tok.lower() not in {"was", "wer", "wie", "warum", "wieso", "wann",
                                       "welche", "welcher", "welches", "oder", "und",
                                       "fuer", "ueber", "eine", "einer", "eines", "einem",
                                       "einen"}]
            try:
                with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
                    futures = {pool.submit(_fetch_excerpt, url, 650, keywords): url
                               for url in excerpt_urls}
                    for future, url in futures.items():
                        try:
                            text = future.result(timeout=8) or ""
                        except Exception:
                            text = ""
                        if text:
                            excerpts[url] = text
            except Exception:
                excerpts = {}

    today = datetime.date.today().strftime("%d.%m.%Y")
    lines = [
        f"Recherche zu '{search_q}' (Stand {today}; bevorzugt: Wikipedia, "
        "Behoerden, Wissenschaft, Qualitaetsmedien):"
    ]
    index = 1
    if wiki[2]:
        lines.append(f"{index}. Wikipedia: {wiki[0]}")
        lines.append(f"   URL: {wiki[1]}")
        lines.append(f"   Inhalt: {wiki[2]}")
        index += 1
    for (title, url, snippet), trusted in picked:
        lines.append(f"{index}. {title} [{_caption(trusted, url)}]")
        lines.append(f"   URL: {url}")
        if snippet:
            lines.append(f"   Kurztext: {snippet[:260]}")
        excerpt = (excerpts.get(url) or "").strip()
        if excerpt:
            lines.append(f"   Auszug: {excerpt[:600]}")
        index += 1
    text = "\n".join(lines)
    if len(text) > MAX_SOURCE_CHARS:
        text = text[:MAX_SOURCE_CHARS].rstrip() + "\n[... gekuerzt]"
    return True, text


def research(query: str, max_results: int = 5) -> Tuple[bool, str]:
    """Recherchiert ein Thema im Internet und gibt Treffer (Titel+URL+Kurztext) zurueck."""
    return reputable_research(query, max_results=max_results)
