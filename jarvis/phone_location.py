"""Standort des Handys abrufen - nur auf Anfrage, ohne Dauer-Tracking.

Zwei Wege:
1. Netz (bevorzugt): Die Begleit-App "Jarvis Standort" laeuft auf dem Handy als
   sichtbarer Vordergrunddienst und beantwortet nur dann eine HTTP-Anfrage,
   wenn Jarvis danach fragt. Bevorzugt laeuft das ueber Tailscale (auch von
   unterwegs), sonst ueber das Heim-WLAN/KDE Connect. Die Handy-Adresse kommt
   aus `tailscale status` bzw. KDE Connect; der Zugriff ist per Token geschuetzt.
2. USB/ADB (optional): ContentProvider der App, nur fuer die ADB-Shell (UID 2000).

Es gibt keinen Cache und keine Hintergrundabfrage.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import socket
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Optional, Tuple

PACKAGE = "de.octofiles.jarvis.location"
CONTENT_URI = "content://de.octofiles.jarvis.location/standort"
ADB_CANDIDATES = (
    Path(__file__).resolve().parent.parent / "tools" / "platform-tools" / "adb",
    shutil.which("adb") and Path(shutil.which("adb")),
)
HTTP_PORT = 8765
HTTP_TIMEOUT_S = 25.0
# WebView-Standort (Jarvis-App) gilt nur kurz als frisch.
WEB_MAX_AGE_S = 600.0
_WEB_LOCATION: Optional[dict[str, Any]] = None
_WEB_LOCK = threading.Lock()
_PROBE_TIMEOUT_S = 1.5
_HTTP_ERRORS = {
    "permission_denied": "Die Standort-Berechtigung fehlt. Bitte in der App "
                         "'Jarvis Standort' auf dem Handy erlauben.",
    "no_fix": "Kein Standort-Fix vom Handy erhalten. Bitte kurz warten, "
              "Ortungsdienste pruefen oder Google Maps am Handy oeffnen.",
    "location_disabled": "Die Ortung ist am Handy ausgeschaltet. Bitte "
                         "Standort/GPS am Handy einschalten.",
    "too_old": "Der letzte Standort am Handy ist zu alt. Bitte Standort/GPS "
               "am Handy kurz aktualisieren.",
    "no_location_service": "Am Handy ist kein Ortungsdienst verfuegbar.",
    "busy": "Die Standort-App ist gerade ausgelastet. Bitte kurz noch einmal fragen.",
}


def _run_cmd(args: list[str], timeout: float = 20.0) -> Tuple[int, str, str]:
    try:
        p = subprocess.run(args, capture_output=True, text=True, timeout=timeout)
        return p.returncode, p.stdout or "", p.stderr or ""
    except subprocess.TimeoutExpired:
        return 124, "", "timeout"
    except OSError as exc:
        return 127, "", str(exc)


def _adb_candidates() -> list[Path]:
    out: list[Path] = []
    for cand in ADB_CANDIDATES:
        if cand and cand not in out:
            out.append(cand)
    return out


def find_adb() -> Optional[Path]:
    for cand in _adb_candidates():
        if cand.is_file() and os.access(cand, os.X_OK):
            return cand
    return None


def _select_device(adb: Path) -> Tuple[Optional[str], str]:
    rc, out, err = _run_cmd([str(adb), "devices", "-l"], timeout=15.0)
    if rc != 0:
        return None, f"adb devices fehlgeschlagen: {err.strip() or 'unbekannter Fehler'}"
    devices: list[tuple[str, str]] = []
    for line in out.splitlines():
        line = line.strip()
        if not line or line.startswith("List of devices") or line.startswith("*"):
            continue
        parts = line.split()
        if len(parts) >= 2:
            devices.append((parts[0], parts[1]))
    ready = [d for d in devices if d[1] == "device"]
    if len(ready) == 1:
        return ready[0][0], ""
    if len(ready) > 1:
        usb = [d for d in ready if ":" not in d[0]]
        if len(usb) == 1:
            return usb[0][0], ""
        return None, "Mehrere Handys per USB/ADB verbunden. Bitte nur das eigene Handy anschliessen."
    for serial, state in devices:
        if state == "unauthorized":
            return None, ("Handy per USB erkannt, aber USB-Debugging ist nicht freigegeben. "
                          "Bitte am Handy 'USB-Debugging zulassen' antippen.")
        if state == "offline":
            return None, "Handy per USB erkannt, ist aber offline. Bitte USB-Kabel neu verbinden."
        if state == "no permissions":
            return None, "Keine USB-Berechtigung fuer das Handy. Bitte USB-Kabel neu verbinden."
    return None, ("Kein Handy per USB verbunden. Fuer den USB-Weg: Datenkabel anschliessen "
                  "und USB-Debugging am Handy einschalten. Alternativ die App "
                  "'Jarvis Standort' auf dem Handy oeffnen (WLAN oder Tailscale).")


def _parse_query_output(out: str) -> dict[str, Any]:
    row = None
    for line in out.splitlines():
        m = re.search(r"Row:\s*\d+\s+(.*)", line)
        if m:
            row = m.group(1)
            break
    if row is None:
        row = out.strip()
    values: dict[str, str] = {}
    for m in re.finditer(r"(\w+)=([^\s,]+)", row):
        values[m.group(1)] = m.group(2)
    error = values.get("error", "")
    if error:
        texts = {
            "permission_denied": ("Standort-Berechtigung der App fehlt. Bitte "
                                  "tools/phone_location/setup_phone.sh ausfuehren."),
            "location_disabled": ("Ortung ist am Handy ausgeschaltet. Bitte Standort/GPS "
                                  "am Handy einschalten."),
            "no_fix": ("Kein Standort-Fix erhalten. Bitte kurz warten, Ortungsdienste "
                       "pruefen oder Google Maps am Handy oeffnen."),
            "too_old": ("Der letzte Standort am Handy ist zu alt. Bitte Standort/GPS "
                        "am Handy kurz aktualisieren."),
        }
        return {"error": texts.get(error, f"Standortabfrage am Handy fehlgeschlagen ({error}).")}
    try:
        lat = float(values["lat"])
        lon = float(values["lon"])
    except (KeyError, ValueError):
        return {"error": ("Standortabfrage lieferte keine gueltigen Werte. "
                          "Bitte App 'Jarvis Standort' aktualisieren.")}
    if not (-90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0):
        return {"error": "Standortabfrage lieferte ungueltige Koordinaten."}
    try:
        acc = float(values.get("acc") or "0")
    except ValueError:
        acc = 0.0
    try:
        age_s = int(float(values.get("age_s") or "0"))
    except ValueError:
        age_s = 0
    fresh = values.get("fresh", "1") in ("1", "true", "True")
    return {
        "lat": lat,
        "lon": lon,
        "acc": acc,
        "provider": values.get("provider", ""),
        "age_s": age_s,
        "fresh": fresh,
    }


def _get_via_adb() -> Tuple[Optional[dict[str, Any]], str]:
    adb = find_adb()
    if not adb:
        return None, ("adb nicht gefunden. Fuer den USB-Weg: Datenkabel anschliessen, "
                      "USB-Debugging einschalten und adb installieren. Alternativ die "
                      "App 'Jarvis Standort' auf dem Handy oeffnen (WLAN oder Tailscale).")
    serial, err = _select_device(adb)
    if not serial:
        return None, err
    base = [str(adb), "-s", serial]
    rc, out, err = _run_cmd(base + ["shell", "pm", "path", PACKAGE], timeout=20.0)
    if rc != 0 or "package:" not in (out or ""):
        return None, ("Die Standort-App ist noch nicht auf dem Handy installiert. Bitte "
                      "tools/phone_location/setup_phone.sh ausfuehren.")
    rc, out, err = _run_cmd(base + ["shell", "content", "query", "--uri", CONTENT_URI],
                            timeout=30.0)
    if rc != 0:
        return None, (f"Standortabfrage am Handy fehlgeschlagen: "
                      f"{err.strip() or out.strip() or 'unbekannter Fehler'}")
    parsed = _parse_query_output(out)
    if parsed.get("error"):
        return None, str(parsed["error"])
    parsed["serial"] = serial
    return parsed, ""


def _http_token() -> str:
    env = os.environ.get("JARVIS_PHONE_LOCATION_TOKEN", "").strip()
    if env:
        return env
    try:
        from jarvis import secrets_store
        return str(secrets_store.get("PHONE_LOCATION_TOKEN") or "").strip()
    except Exception:
        return ""


def _tailscale_bin() -> str:
    env = os.environ.get("JARVIS_TAILSCALE_BIN", "").strip()
    if env and os.path.isfile(env):
        return env
    exe = shutil.which("tailscale")
    if exe:
        return exe
    if os.path.isfile("/usr/bin/tailscale"):
        return "/usr/bin/tailscale"
    return ""


def _tailscale_phone() -> dict[str, Any]:
    """Sucht das eigene Handy in Tailscale und liefert Adresse/Status.

    Standard: Android-Geraet. Bei mehreren Geraeten Name, DNS-Name oder IP
    mit JARVIS_TAILSCALE_PHONE fest vorgeben.
    """
    exe = _tailscale_bin()
    if not exe:
        return {"state": "no_cli",
                "error": "Tailscale ist auf dem PC nicht gefunden."}
    rc, out, err = _run_cmd([exe, "status", "--json"], timeout=5.0)
    if rc != 0:
        return {"state": "error",
                "error": "Tailscale-Status am PC ist nicht abrufbar. Bitte Tailscale am PC pruefen."}
    try:
        data = json.loads(out)
    except ValueError:
        return {"state": "error", "error": "Tailscale-Status am PC ist ungueltig."}
    if not isinstance(data, dict):
        return {"state": "error", "error": "Tailscale-Status am PC ist ungueltig."}
    if str(data.get("BackendState") or "") not in ("Running", ""):
        return {"state": "error",
                "error": "Tailscale ist am PC nicht aktiv. Bitte Tailscale am PC einschalten."}
    want = os.environ.get("JARVIS_TAILSCALE_PHONE", "").strip().casefold()
    peers: list[dict[str, Any]] = []
    for peer in (data.get("Peer") or {}).values():
        if not isinstance(peer, dict):
            continue
        os_name = str(peer.get("OS") or "").casefold()
        parts = [str(peer.get(key) or "") for key in
                 ("HostName", "DNSName", "GivenName", "Nickname")]
        name = " ".join(p for p in parts if p).strip()
        low = name.casefold()
        ips = peer.get("TailscaleIPs") or []
        ipv4 = next((str(ip) for ip in ips
                     if isinstance(ip, str) and ":" not in ip), "")
        if not ipv4:
            continue
        if want:
            if want not in low and want != ipv4:
                continue
        elif os_name != "android":
            continue
        peers.append({
            "ip": ipv4,
            "name": name or ipv4,
            "online": bool(peer.get("Online")),
        })
    if not peers:
        return {"state": "not_found",
                "error": ("Kein Handy in Tailscale gefunden. Bitte am Handy die "
                          "Tailscale-App einschalten oder JARVIS_TAILSCALE_PHONE setzen.")}
    if len(peers) > 1 and not want:
        return {"state": "ambiguous",
                "error": ("Mehrere Android-Geraete in Tailscale. Bitte "
                          "JARVIS_TAILSCALE_PHONE auf den Handy-Namen setzen.")}
    peer = peers[0]
    if not peer["online"]:
        return {"state": "offline", "name": peer["name"],
                "error": ("Das Handy ist per Tailscale offline. Bitte am Handy die "
                          "Tailscale-App einschalten.")}
    return {"state": "online", "ip": peer["ip"], "name": peer["name"],
            "url": f"http://{peer['ip']}:{HTTP_PORT}"}


def _kdeconnect_url() -> str:
    """Liefert die WLAN-Adresse des eigenen Handys (nicht irgendeines Geraets).

    Mit JARVIS_KDE_CONNECT_DEVICE wird der Name/ID-Teil festgelegt. Ohne Angabe
    wird nur bei genau einem Geraet dessen Adresse genutzt. Kein gespeicherter
    IP-Fallback: Der Token geht nur an ein aktuell von KDE Connect gemeldetes Geraet.
    """
    exe = shutil.which("kdeconnect-cli")
    if not exe and os.path.isfile("/usr/bin/kdeconnect-cli"):
        exe = "/usr/bin/kdeconnect-cli"
    if not exe:
        return ""
    rc, out, _ = _run_cmd([exe, "-l"], timeout=4.0)
    if rc != 0:
        return ""
    want = os.environ.get("JARVIS_KDE_CONNECT_DEVICE", "").strip().casefold()
    found: list[str] = []
    for line in out.splitlines():
        m = re.search(r"\bon\s+([0-9A-Fa-f:.]+)\s+via\b", line)
        if not m:
            continue
        ip = m.group(1).strip(".")
        if not ip or ip.startswith("127.") or ip == "::1":
            continue
        low = line.casefold()
        if want and want not in low:
            continue
        host = f"[{ip}]" if ":" in ip else ip
        found.append(f"http://{host}:{HTTP_PORT}")
    if not want and len(found) != 1:
        return ""
    return found[0] if found else ""


def _http_candidates() -> list[tuple[str, str]]:
    """Liefert (Basis-URL, Quelle) in Wunschreihenfolge.

    1. JARVIS_PHONE_LOCATION_URL (nur fuer Tests/Experten, fest vorgegeben)
    2. Tailscale (wenn das Handy dort online ist) - funktioniert auch unterwegs
    3. Heim-WLAN ueber KDE Connect
    """
    env = os.environ.get("JARVIS_PHONE_LOCATION_URL", "").strip()
    if env:
        return [(env.rstrip("/"), "override")]
    out: list[tuple[str, str]] = []
    ts = _tailscale_phone()
    ts_url = str(ts.get("url") or "")
    if ts_url:
        out.append((ts_url, "tailscale"))
    lan = _kdeconnect_url()
    if lan and all(lan != base for base, _ in out):
        out.append((lan, "lan"))
    return out


def _http_base_url() -> str:
    cands = _http_candidates()
    return cands[0][0] if cands else ""


def _tcp_probe(base: str, timeout: float = _PROBE_TIMEOUT_S) -> bool:
    try:
        parsed = urllib.parse.urlparse(base)
        host = parsed.hostname
        port = parsed.port or HTTP_PORT
        if not host:
            return False
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def _not_reachable_message() -> str:
    ts = _tailscale_phone()
    if ts.get("state") == "offline":
        return str(ts.get("error"))
    return ("Die Standort-App auf dem Handy ist nicht erreichbar. Bitte die App "
            "'Jarvis Standort' auf dem Handy oeffnen und WLAN/Tailscale pruefen.")


def _get_via_http() -> Tuple[Optional[dict[str, Any]], str]:
    if os.environ.get("JARVIS_PHONE_LOCATION_HTTP", "").strip().lower() in (
            "0", "false", "off", "no"):
        return None, "WLAN-/Tailscale-Standortabfrage ist aus."
    token = _http_token()
    if not token:
        return None, ("Die Standort-App ist noch nicht eingerichtet (kein Token). "
                      "Bitte die App 'Jarvis Standort' auf dem Handy installieren und oeffnen.")
    candidates = _http_candidates()
    if not candidates:
        ts = _tailscale_phone()
        if ts.get("state") in ("offline", "not_found", "ambiguous", "error"):
            return None, str(ts.get("error"))
        return None, ("Handy weder im WLAN noch in Tailscale gefunden. Bitte KDE "
                      "Connect oder die Tailscale-App auf dem Handy oeffnen.")
    last_error = ""
    reachable = False
    for base, source in candidates:
        if not _tcp_probe(base):
            continue
        reachable = True
        url = base + "/standort?" + urllib.parse.urlencode({"token": token})
        req = urllib.request.Request(url, headers={"Accept": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT_S) as resp:
                raw = resp.read(65536).decode("utf-8", "replace")
        except urllib.error.HTTPError as exc:
            if exc.code == 403:
                return None, ("Die Standort-App hat den Zugriff abgelehnt (Token passt nicht). "
                              "Bitte App 'Jarvis Standort' neu installieren.")
            last_error = (f"Die Standort-App auf dem Handy antwortet fehlerhaft "
                          f"(HTTP {exc.code}).")
            continue
        except ConnectionResetError:
            return None, ("Die Standort-App auf dem Handy hat die Verbindung abgebrochen. "
                          "Bitte die App aktualisieren (Version 2.1) und neu starten.")
        except Exception:
            last_error = _not_reachable_message()
            continue
        try:
            data = json.loads(raw)
        except ValueError:
            return None, "Die Standort-App hat eine ungueltige Antwort geliefert."
        if not isinstance(data, dict):
            return None, "Die Standort-App hat eine ungueltige Antwort geliefert."
        if not data.get("ok"):
            code = str(data.get("error") or "").strip()
            if not code:
                return None, ("Die Standort-App auf dem Handy meldet einen leeren Fehler. "
                              "Bitte die App aktualisieren (Version 2.1) und neu starten.")
            return None, _HTTP_ERRORS.get(
                code, f"Standortabfrage am Handy fehlgeschlagen ({code}).")
        try:
            lat = float(data["lat"])
            lon = float(data["lon"])
        except (KeyError, TypeError, ValueError):
            return None, "Die Standort-App lieferte keine gueltigen Werte."
        if not (-90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0):
            return None, "Die Standort-App lieferte ungueltige Koordinaten."
        try:
            acc = float(data.get("acc") or 0.0)
        except (TypeError, ValueError):
            acc = 0.0
        try:
            age_s = int(float(data.get("age_s") or 0))
        except (TypeError, ValueError):
            age_s = 0
        return {
            "lat": lat,
            "lon": lon,
            "acc": acc,
            "provider": str(data.get("provider") or ""),
            "age_s": age_s,
            "fresh": bool(data.get("fresh", True)),
            "serial": "wlan" if source == "lan" else ("tailscale" if source == "tailscale" else source),
        }, ""
    if reachable and last_error:
        return None, last_error
    return None, _not_reachable_message()


def store_web_location(lat: Any, lon: Any, acc: Any = 0.0,
                       ts: Any = None) -> Tuple[bool, str]:
    """Speichert einen Standort, den die Jarvis-App im WebView geholt hat."""
    global _WEB_LOCATION
    try:
        lat_f = float(lat)
        lon_f = float(lon)
    except (TypeError, ValueError):
        return False, "Ungueltige Koordinaten."
    if not (-90.0 <= lat_f <= 90.0 and -180.0 <= lon_f <= 180.0):
        return False, "Ungueltige Koordinaten."
    try:
        acc_f = float(acc or 0.0)
    except (TypeError, ValueError):
        acc_f = 0.0
    if acc_f < 0 or acc_f > 200000:
        acc_f = 0.0
    now = time.time()
    stamp = now
    if ts is not None and str(ts).strip() != "":
        try:
            stamp = float(ts)
        except (TypeError, ValueError):
            stamp = now
        if stamp > 1e12:  # Millisekunden aus JavaScript
            stamp /= 1000.0
        if stamp > now + 120:
            stamp = now
    age = max(0.0, now - stamp)
    if age > WEB_MAX_AGE_S:
        return False, ("Der empfangene Standort ist zu alt "
                       f"({int(age // 60)} Min.). Bitte am Handy neu abfragen.")
    with _WEB_LOCK:
        _WEB_LOCATION = {
            "lat": lat_f, "lon": lon_f, "acc": acc_f,
            "ts": stamp, "provider": "webview",
        }
    return True, ""


def clear_web_location() -> None:
    global _WEB_LOCATION
    with _WEB_LOCK:
        _WEB_LOCATION = None


def get_web_location() -> Tuple[Optional[dict[str, Any]], str]:
    """Frischen WebView-Standort liefern (nur < WEB_MAX_AGE_S)."""
    with _WEB_LOCK:
        entry = dict(_WEB_LOCATION) if _WEB_LOCATION else None
    if not entry:
        return None, ""
    age = max(0.0, time.time() - float(entry.get("ts") or 0.0))
    if age > WEB_MAX_AGE_S:
        return None, ("Der Standort vom Handy ist zu alt "
                      f"({int(age // 60)} Min.). Bitte in der Jarvis-App "
                      "den Standort neu senden.")
    return {
        "lat": float(entry["lat"]),
        "lon": float(entry["lon"]),
        "acc": float(entry.get("acc") or 0.0),
        "age_s": int(age),
        "fresh": True,
        "provider": "webview",
        "serial": "webview",
    }, ""


def get_phone_location() -> Tuple[Optional[dict[str, Any]], str]:
    """Liefert (Standort, Fehlertext).

    Zuerst zaehlt der frische Standort aus der Jarvis-App (WebView).
    Danach folgen die Begleit-App per Tailscale/WLAN und ADB als Fallback.
    """
    web_loc, web_err = get_web_location()
    if web_loc:
        return web_loc, ""
    adb_loc, adb_err = _get_via_adb()
    if adb_loc:
        return adb_loc, ""
    http_loc, http_err = _get_via_http()
    if http_loc:
        return http_loc, ""
    if _http_token():
        err = http_err or adb_err or "Handy-Standort nicht verfuegbar."
        if web_err:
            err = f"{err} {web_err}"
        return None, err
    if adb_err and http_err:
        err = f"{adb_err} Alternativ: {http_err}"
        if web_err:
            err = f"{err} {web_err}"
        return None, err
    err = adb_err or http_err or "Handy-Standort nicht verfuegbar."
    if web_err:
        err = f"{web_err} {err}".strip()
    hint = ("Tipp: In der Jarvis-App auf dem Handy das Standort-Symbol "
            "antippen und die Android-Berechtigung erlauben.")
    if "Jarvis-App" not in err:
        err = f"{err} {hint}".strip()
    return None, err
