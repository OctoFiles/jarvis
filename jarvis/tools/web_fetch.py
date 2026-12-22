"""Schritt 10: Webseite als Text lesen (Tool ``fetch_url``).

Nutzt die vorhandenen Abhaengigkeiten ``requests`` und ``html2text`` (keine
neuen Pakete). Downloads werden begrenzt (Groesse und Zeichenzahl) und nur
HTTP/HTTPS akzeptiert. Das Tool oeffnet keinen Browser; dafuer bleibt
``open_url`` zustaendig, fuer Suchergebnisse ``research``.
"""
from __future__ import annotations

import html as _html
import ipaddress
import re
import socket
import urllib.parse
from html.parser import HTMLParser
from typing import Any, Optional, Tuple

import requests

HEADERS = {
    "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                   "(KHTML, like Gecko) Chrome/120.0 Safari/537.36"),
    "Accept-Language": "de-DE,de;q=0.9,en;q=0.5",
}
TIMEOUT = (5, 10)
MAX_DOWNLOAD_BYTES = 2_000_000
DEFAULT_MAX_CHARS = 6000
MAX_CHARS_LIMIT = 12000


class _TextExtractor(HTMLParser):
    """Einfacher HTML->Text-Fallback, falls html2text nicht verfuegbar ist."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts = []
        self._skip = 0

    def handle_starttag(self, tag, attrs):
        tag = tag.lower()
        if tag in ("script", "style", "noscript", "svg", "template"):
            self._skip += 1
        elif tag in ("p", "div", "br", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6"):
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag.lower() in ("script", "style", "noscript", "svg", "template") and self._skip:
            self._skip -= 1

    def handle_data(self, data):
        if not self._skip and data:
            self.parts.append(data)

    def text(self) -> str:
        return "".join(self.parts)


def _normalize_url(url: str) -> str:
    text = str(url or "").strip().strip("<>\"'")
    if not text:
        return ""
    if "://" not in text:
        text = "https://" + text
    parsed = urllib.parse.urlparse(text)
    if parsed.scheme.lower() not in ("http", "https"):
        return ""
    if not parsed.netloc:
        return ""
    return text


def _blocked_ip(value: str) -> bool:
    """True fuer lokale/private/reservierte IP-Adressen (SSRF-Schutz)."""
    try:
        ip = ipaddress.ip_address(str(value or "").split("%")[0])
    except ValueError:
        return False
    return bool(ip.is_private or ip.is_loopback or ip.is_link_local
                or ip.is_reserved or ip.is_multicast or ip.is_unspecified)


def check_url_safety(url: str) -> str:
    """SSRF-Pruefung fuer http(s)-URLs. Leerer String = erlaubt.

    Blockt localhost, lokale Namen und private/reservierte IP-Adressen -
    auch wenn ein Hostname erst per DNS darauf zeigt. Kann der Hostname
    nicht aufgeloest werden, entscheidet spaeter der HTTP-Aufruf (der
    scheitert dann ohnehin).
    """
    target = _normalize_url(url)
    if not target:
        return "Ungueltige oder fehlende URL. Erlaubt sind nur http:// und https://."
    parsed = urllib.parse.urlparse(target)
    host = (parsed.hostname or "").strip().lower().rstrip(".")
    if not host:
        return "URL ohne gueltigen Host."
    if (host == "localhost" or host.endswith(".localhost")
            or host.endswith(".local") or host.endswith(".internal")):
        return "Zugriff auf lokale Adressen ist nicht erlaubt (SSRF-Schutz)."
    if _blocked_ip(host):
        return "Zugriff auf private/lokale IP-Adressen ist nicht erlaubt (SSRF-Schutz)."
    try:
        port = parsed.port or (443 if parsed.scheme.lower() == "https" else 80)
    except ValueError:
        return "URL hat einen ungueltigen Port."
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except OSError:
        infos = []
    for info in infos:
        addr = info[4][0] if len(info) > 4 and info[4] else ""
        if addr and _blocked_ip(addr):
            return ("Hostname zeigt auf eine private/lokale IP-Adresse "
                    "(SSRF-Schutz).")
    return ""


def _html_to_text(markup: str, fallback_title: str = "") -> str:
    title = fallback_title
    match = re.search(r"<title[^>]*>(.*?)</title>", markup or "", re.DOTALL | re.I)
    if match:
        title = _html.unescape(re.sub(r"<[^>]+>", "", match.group(1))).strip()
    text = ""
    try:
        import html2text  # vorhanden in der venv
        converter = html2text.HTML2Text()
        converter.ignore_images = True
        converter.ignore_links = True
        converter.body_width = 0
        converter.unicode_snob = True
        text = converter.handle(markup or "")
    except Exception:
        parser = _TextExtractor()
        try:
            parser.feed(markup or "")
            parser.close()
            text = parser.text()
        except Exception:
            text = re.sub(r"<script[^>]*>.*?</script>|<style[^>]*>.*?</style>", " ",
                          markup or "", flags=re.DOTALL | re.I)
            text = _html.unescape(re.sub(r"<[^>]+>", " ", text))
    text = re.sub(r"[ \t]+\n", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    return (f"{title}\n\n{text}" if title and title not in text[:200] else text).strip()


def _read_response_text(response: Any) -> Tuple[str, bool]:
    """Liest Antworttext mit Groessenlimit; unterstuetzt echte und Fake-Responses."""
    truncated = False
    raw = b""
    iter_content = getattr(response, "iter_content", None)
    if callable(iter_content):
        try:
            for chunk in iter_content(chunk_size=16384):
                if not chunk:
                    continue
                if isinstance(chunk, str):
                    chunk = chunk.encode("utf-8", "replace")
                raw += chunk
                if len(raw) >= MAX_DOWNLOAD_BYTES:
                    raw = raw[:MAX_DOWNLOAD_BYTES]
                    truncated = True
                    break
        except Exception:
            raw = b""
    if raw:
        encoding = str(getattr(response, "encoding", "") or "utf-8")
        try:
            text = raw.decode(encoding, errors="replace")
        except LookupError:
            text = raw.decode("utf-8", errors="replace")
        return text, truncated
    text = str(getattr(response, "text", "") or "")
    if len(text) > MAX_DOWNLOAD_BYTES:
        text = text[:MAX_DOWNLOAD_BYTES]
        truncated = True
    return text, truncated


def fetch_url(url: str, max_chars: int = DEFAULT_MAX_CHARS) -> Tuple[bool, str]:
    """Laedt eine Webseite und liefert sie als lesbaren Text (gekuerzt)."""
    target = _normalize_url(url)
    if not target:
        return False, ("Ungueltige oder fehlende URL. Erlaubt sind nur "
                       "http:// und https://.")
    safety = check_url_safety(target)
    if safety:
        return False, safety
    try:
        max_chars_i = int(max_chars)
    except (TypeError, ValueError):
        max_chars_i = DEFAULT_MAX_CHARS
    max_chars_i = max(500, min(max_chars_i, MAX_CHARS_LIMIT))
    response = None
    try:
        try:
            response = requests.get(target, headers=HEADERS, timeout=TIMEOUT, stream=True)
        except TypeError as exc:
            # Manche (Test-)Doubles akzeptieren kein stream-Argument.
            if "stream" not in str(exc):
                raise
            response = requests.get(target, headers=HEADERS, timeout=TIMEOUT)
        raiser = getattr(response, "raise_for_status", None)
        if callable(raiser):
            raiser()
    except Exception as exc:  # noqa: BLE001
        return False, f"Webseite konnte nicht geladen werden: {exc}"
    try:
        headers = getattr(response, "headers", {}) or {}
        try:
            content_type = str(headers.get("Content-Type") or headers.get("content-type") or "").lower()
        except Exception:
            content_type = ""
        raw_text, download_truncated = _read_response_text(response)
        if not raw_text.strip():
            return False, "Webseite lieferte keinen Textinhalt."
        is_html = ("text/html" in content_type or "application/xhtml" in content_type
                   or not content_type and bool(re.search(r"<html|<!doctype\s+html", raw_text[:1000], re.I)))
        if content_type and not is_html and not any(
                token in content_type for token in ("text/", "json", "xml", "javascript")):
            return False, (f"Webseite hat keinen Textinhalt (Content-Type: "
                           f"{content_type.split(';')[0].strip() or 'unbekannt'}).")
        final_url = str(getattr(response, "url", "") or target)
        if is_html:
            text = _html_to_text(raw_text)
        else:
            text = raw_text.strip()
        if final_url and final_url != target:
            text = f"URL: {final_url}\n\n{text}"
        if not text.strip():
            return False, "Webseite enthaelt nach der Textextraktion keinen lesbaren Inhalt."
        cut = False
        if len(text) > max_chars_i:
            text = text[:max_chars_i].rstrip()
            cut = True
        if cut or download_truncated:
            text += "\n[... gekuerzt]"
        return True, text
    finally:
        close = getattr(response, "close", None)
        if callable(close):
            try:
                close()
            except Exception:
                pass
