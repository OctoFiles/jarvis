"""Tests fuer den automatischen Whisper-Download (ohne Netzwerk).

Der echte Download (~1,5 GB fuer 'medium') wird hier absichtlich nicht
angestossen. Geprueft wird die Pfad-/Cache-Logik und dass ein bereits
vorhandenes Modell sofort zurueckkehrt.
"""
import os
import sys

sys.path.insert(0, ".")

from jarvis.voice.stt import (
    WHISPER_MODEL_BYTES,
    TranscriberError,
    download_whisper_model,
    has_cached_whisper_model,
    whisper_cache_root,
)

assert "medium" in WHISPER_MODEL_BYTES
assert WHISPER_MODEL_BYTES["medium"] > WHISPER_MODEL_BYTES["small"]

root = whisper_cache_root("small")
assert root.endswith(os.path.join("models--Systran--faster-whisper-small")), root

messages = []
if has_cached_whisper_model("small"):
    download_whisper_model("small", messages.append)
    assert messages == [], f"cached Modell darf nichts laden: {messages}"
    print("Cache-Treffer OK: small wird nicht erneut geladen")
else:
    print("Hinweis: 'small' ist nicht im Cache - Download-Test uebersprungen")

try:
    download_whisper_model("")
except TranscriberError as exc:
    assert "Modell" in str(exc), exc
    print("Leerer Modellname OK")
else:
    raise AssertionError("leerer Modellname muss einen Fehler ausloesen")

# Fehlgeschlagener Download wird 5 Minuten gemerkt (kein Endlos-Versuch pro
# Sprachbefehl). Der Eintrag wird hier kuenstlich gesetzt - ohne Netzwerk.
import time

from jarvis.voice import stt

stt._download_failures["medium"] = (time.monotonic(), "Testfehler: offline")
try:
    download_whisper_model("medium")
except TranscriberError as exc:
    assert "Testfehler" in str(exc), exc
    print("Fehler-Cache OK: kein erneuter Downloadversuch")
else:
    raise AssertionError("gespeicherter Fehler muss sofort greifen")
finally:
    stt._download_failures.pop("medium", None)

print("WHISPER DOWNLOAD TEST OK")
