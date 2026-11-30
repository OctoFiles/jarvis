"""Wartet auf den Keep-Cookie im Tresor und loest ihn sofort ein.

Der oauth_token aus accounts.google.com/EmbeddedSetup ist nur wenige Minuten
und nur einmal gueltig. Dieses Skript pollt den Tresor alle 2 Sekunden und
tauscht den Wert sofort gegen den Master-Token, damit kein Zeitverlust durch
Hin- und Herschreiben entsteht.

Aufruf:  venv/Scripts/python.exe tools/keep_login_watch.py [minuten]
Log:     %TEMP%/keep_login_watch.log   (enthaelt nie Secrets)
"""

import os
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "skills"))

import jarvis.secrets_store as ss  # noqa: E402

if os.path.isdir(r"D:\Jarvis\JarvisData\data"):
    ss.data_dir = lambda: r"D:\Jarvis\JarvisData\data"

import google_keep as gk  # noqa: E402

LOG = os.path.join(tempfile.gettempdir(), "keep_login_watch.log")


def log(text: str) -> None:
    line = "%s %s" % (time.strftime("%H:%M:%S"), text)
    print(line, flush=True)
    with open(LOG, "a", encoding="utf-8") as handle:
        handle.write(line + "\n")


def main() -> int:
    minutes = 20.0
    if len(sys.argv) > 1:
        try:
            minutes = float(sys.argv[1])
        except ValueError:
            pass
    deadline = time.time() + minutes * 60
    log("Warte auf GOOGLE_KEEP_OAUTH_TOKEN (%d min)" % int(minutes))
    seen = ""
    while time.time() < deadline:
        value = str(ss.get("GOOGLE_KEEP_OAUTH_TOKEN") or "").strip()
        if value and value != seen and value.startswith("oauth2"):
            seen = value
            log("Cookie angekommen (%d Zeichen), loese ein ..." % len(value))
            ok, message = gk._login(oauth_token=value)
            if ok:
                log("OK " + message)
                log("Master: " + ss.masked("GOOGLE_KEEP_MASTER"))
                return 0
            log("FEHLGESCHLAGEN " + message[:300])
            try:
                ss.delete("GOOGLE_KEEP_OAUTH_TOKEN")
            except Exception:
                pass
            log("Bereit fuer den naechsten Cookie")
        time.sleep(2)
    log("Zeit abgelaufen, kein Erfolg")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
