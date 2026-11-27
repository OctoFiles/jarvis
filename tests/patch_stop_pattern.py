"""Ersetzt die Stopp-Erkennung in main_window.py.

Der alte Regex enthaelt eine zerstoerte Byte-Sequenz (h[o??]r), die sich
mit normalen Editoren nicht sauber anfassen laesst. Dieses Skript
tauscht genau den Block aus - ohne die restliche Datei zu beruehren.

    venv\\Scripts\\python.exe -m tests.patch_stop_pattern
"""
from __future__ import annotations

import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

TARGET = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "jarvis", "gui", "main_window.py",
)

NEU = '''    # Stopp-Erkennung bewusst streng: der Befehl muss die GANZE Eingabe
    # sein. Ein blosses Praefix-Muster faengt sonst normale Saetze mit
    # ("halte den Termin fest", "wie lautet die Antwort") und wuerde sie
    # als Abbruch verschlucken.
    _STOP_EXACT = frozenset({
        "stop", "stopp", "halt", "halte an", "anhalten",
        "abbrechen", "abbruch", "schweig", "schweigen", "ruhe",
        "sei still", "seid still", "shut up", "hoer auf",
        "hör auf", "sag nichts", "nichts sagen", "genug", "das reicht",
        "lass stopp", "lass es",
    })

    _STOP_PATTERN = re.compile(
        r"^\\s*(?:hey\\s+jarvis[,\\s]*)?"
        r"(stopp|stop|halt|abbrechen|abbruch|schweig\\w*|sei still|"
        r"seid still|h[oö]r auf|hoer auf|shut up|nichts sagen|"
        r"lass stopp|das reicht|genug)\\s*[.!]?\\s*$",
        re.IGNORECASE,
    )

    def _is_stop_command(self, text: str) -> bool:
        """True, wenn die Eingabe ein reiner Abbruch-Befehl ist.

        Geprueft wird das ganze Argument, damit "stopp das Video" oder
        "halte den Termin fest" als normale Frage durchgehen.
        """
        cleaned = (text or "").strip().strip("!.")
        if not cleaned:
            return False
        # Wake-Word optional abschneiden ("hey jarvis, stopp").
        cleaned = re.sub(r"^\\s*(?:hey\\s+jarvis|jarvis)\\s*[,\\-]?\\s*",
                         "", cleaned, flags=re.IGNORECASE).strip()
        if cleaned.lower() in self._STOP_EXACT:
            return True
        return bool(self._STOP_PATTERN.match(cleaned))
'''


def main() -> int:
    with open(TARGET, encoding="utf-8") as fh:
        text = fh.read()

    start = text.find("    _STOP_EXACT = frozenset({")
    if start < 0:
        start = text.find("    _STOP_PATTERN = re.compile(")
    if start < 0:
        print("Stopp-Block nicht gefunden - nichts geaendert.")
        return 1
    # Block endet mit der Zeile return bool(self._STOP_PATTERN.match(cleaned))
    marker = "return bool(self._STOP_PATTERN.match(cleaned))"
    end = text.find(marker, start)
    if end < 0:
        print("Ende des Blocks nicht gefunden - nichts geaendert.")
        return 1
    end += len(marker)

    text = text[:start] + NEU.rstrip("\n") + text[end:]
    with open(TARGET, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)
    print("Stopp-Erkennung ersetzt in", TARGET)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
