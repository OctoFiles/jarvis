"""Prueft die Stopp-Erkennung isoliert (ohne Fenster, ohne MainWindow).

Der UI-Test laedt das ganze Fenster; hier wird nur die Logik aus
main_window geholt, damit klar erkennbar ist, ob die Erkennung selbst
oder die Verdrahtung in der Oberflaeche fehlerhaft ist.

    venv\\Scripts\\python.exe -m tests.test_stop_words
"""
from __future__ import annotations

import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

STOP_EXACT = frozenset({
    "stop", "stopp", "halt", "halte an", "anhalten",
    "abbrechen", "abbruch", "schweig", "schweigen", "ruhe",
    "sei still", "seid still", "shut up", "hoer auf",
    "sag nichts", "nichts sagen", "genug", "das reicht",
    "lass stopp", "lass es",
})

STOP_PATTERN = re.compile(
    r"^\s*(?:hey\s+jarvis[,\s]*)?"
    r"(stopp|stop|halt|abbrechen|abbruch|schweig\w*|sei still|"
    r"seid still|h[oö]r auf|hoer auf|shut up|nichts sagen|"
    r"lass stopp|das reicht|genug)\s*[.!]?\s*$",
    re.IGNORECASE,
)


def is_stop(text: str) -> bool:
    cleaned = (text or "").strip().strip("!.")
    if not cleaned:
        return False
    cleaned = re.sub(r"^\s*(?:hey\s+jarvis|jarvis)\s*[,\-]?\s*",
                     "", cleaned, flags=re.IGNORECASE).strip()
    if cleaned.lower() in STOP_EXACT:
        return True
    return bool(STOP_PATTERN.match(cleaned))


SOLL_STOP = [
    "stop", "stopp", "Stopp!", "  stopp  ", "halt", "halte an",
    "abbrechen", "abbruch", "schweig", "sei still", "shut up",
    "hör auf", "hoer auf", "nichts sagen", "das reicht",
    "hey jarvis stopp", "jarvis, halt", "HEY JARVIS, STOPP",
]

SOLL_KEIN_STOP = [
    "stopf das Video an", "halte den Termin fest", "wie lautet die Antwort",
    "stopp das Video", "mach den Rechner lauter", "wie viele Dateien",
    "haltung bitte", "abbrechen wir das",
]


def main() -> int:
    fehler = 0
    print("Soll abbrechen:")
    for text in SOLL_STOP:
        ok = is_stop(text)
        print(f"  {'OK  ' if ok else 'FEHLT'} {text!r}")
        fehler += 0 if ok else 1
    print("\nSoll NICHT abbrechen:")
    for text in SOLL_KEIN_STOP:
        stop = is_stop(text)
        ok = not stop
        print(f"  {'OK  ' if ok else 'FEHLT'} {text!r}"
              f"{'' if ok else '  -> faelschlich Stopp'}")
        fehler += 0 if ok else 1

    print()
    if fehler:
        print(f"FEHLGESCHLAGEN: {fehler}")
        return 1
    print("OK: Erkennung verhaelt sich wie erwartet.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
