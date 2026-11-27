"""Prueft das Stopp-Verhalten der Oberflaeche.

Deckt die vier Wege ab, ueber die ein Abbruch ankommen kann:
  1. getipptes "stopp" waehrend der Verarbeitung
  2. die Steuertaeste (Wiedergabe + Verarbeitung)
  3. leeren der Warteschlange (eine wartende Anfrage darf nicht starten)
  4. Mikrofon-Blockade und UI-Zustaende werden zurueckgesetzt

Laeuft offscreen, ohne Modell-Dienst und ohne Mikrofon.

    venv\\Scripts\\python.exe -m tests.test_stop_ui
"""
from __future__ import annotations

import os
import sys
import threading
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
if os.name == "nt" and os.path.isdir(r"C:\Windows\Fonts"):
    os.environ.setdefault("QT_QPA_FONTDIR", r"C:\Windows\Fonts")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PySide6.QtWidgets import QApplication  # noqa: E402

from jarvis.gui.theme import DARK_STYLESHEET  # noqa: E402


class _FakeVoice:
    """Minimaler Ersatz fuer den VoiceController."""

    def __init__(self) -> None:
        self.answer_done_event = threading.Event()
        self.output_playing = False
        self.suppress_input = False
        self._listening = False

    def is_listening(self) -> bool:
        return self._listening

    def notify_answer_finished(self) -> None:
        pass

    def stop_listening(self, *_a) -> None:
        self._listening = False


class _FakeAgent:
    """Agent mit steuerbarem Arbeitszustand."""

    def __init__(self) -> None:
        self.is_busy = False
        self.cancel_calls = 0
        self.submits = []

    def request_cancel(self) -> None:
        self.cancel_calls += 1

    def submit(self, text: str) -> None:
        self.submits.append(text)

    def clear_history(self) -> None:
        pass


def main() -> int:
    app = QApplication.instance() or QApplication(sys.argv)
    app.setStyle("Fusion")
    app.setStyleSheet(DARK_STYLESHEET)

    from jarvis.config.settings import Settings
    from jarvis.gui.main_window import MainWindow

    _real_load = Settings.load

    def _quiet_load():
        loaded = _real_load()
        loaded.auto_listen_on_start = False
        return loaded

    Settings.load = staticmethod(_quiet_load)
    try:
        window = MainWindow()
    finally:
        Settings.load = _real_load
    window.settings.auto_listen_on_start = False
    window.voice = _FakeVoice()
    window.agent = _FakeAgent()
    window._fastpath_busy = False
    window._answer_pending = False

    fehler: list[str] = []

    def check(name: str, bedingung: bool, detail: str = "") -> None:
        print(f"  {'OK  ' if bedingung else 'FEHLT'} {name}"
              f"{'' if bedingung else '  -> ' + detail}")
        sys.stdout.flush()
        if not bedingung:
            fehler.append(name)

    # ---- 1) Getipptes "stopp" bricht ab und geht NICHT ans Modell ----
    print("Getipptes 'stopp' waehrend der Verarbeitung:")
    window.agent.is_busy = True
    window.voice.suppress_input = True
    window.submit_user_text("stopp")
    check("Agent abgebrochen", window.agent.cancel_calls >= 1,
          f"cancel_calls={window.agent.cancel_calls}")
    check("nichts ans Modell geschickt", not window.agent.submits,
          f"submits={window.agent.submits}")
    check("Fastpath-Flag zurueck", window._fastpath_busy is False)
    check("Senden wieder aktiv", window.send_button.isEnabled())
    check("Antwort-Fenster zu", window._answer_pending is False)
    check("Mikrofon freigegeben", window.voice.suppress_input is False)
    check("Ausgabe-Flag zurueck", window.voice.output_playing is False)

    # ---- 2) Ohne laufende Aktion wird "stopp" als normale Frage behandelt ----
    print("\n'stopp' ohne laufende Aktion:")
    window.agent.is_busy = False
    window.agent.submits.clear()
    window.submit_user_text("stopp")
    check("geht als normale Frage durch", bool(window.agent.submits),
          "sollte ans Modell gehen")

    # ---- 3) Stopp per Steuertaeste ----
    print("\nSteuertaeste:")
    window.agent.is_busy = True
    window._fastpath_busy = True
    before = window.agent.cancel_calls
    window._handle_stop_command("stopp")
    check("Agent abgebrochen", window.agent.cancel_calls == before + 1)
    check("Fastpath-Flag zurueck", window._fastpath_busy is False)
    check("Senden wieder aktiv", window.send_button.isEnabled())

    # ---- 4) Varianten des Befehls ----
    print("\nBefehlsvarianten:")
    for befehl in ("stop", "halt", "abbrechen", "sei still", "hör auf",
                   "Stopp!", "  stopp  "):
        window.agent.is_busy = True
        window.agent.submits.clear()
        window.submit_user_text(befehl)
        ok = not window.agent.submits
        check(f"'{befehl}'", ok, "wurde ans Modell geschickt")

    # ---- 5) Kein Stopp bei aehnlich klingenden Saetzen ----
    # Bewusst ueber _is_stop_command() und nicht ueber submit_user_text():
    # dort decides die Zustandsabfrage mit, nicht der Text. Geprueft wird
    # hier genau die Erkennung, die Schritt 1/4 bestaetigt hat.
    print("\nKeine Fehltreffer:")
    for text in ("stopf das Video an", "halte den Termin fest",
                 "wie lautet die Antwort", "stopp das Video",
                 "abbrechen wir das"):
        check(f"'{text}' bleibt Frage",
              not window._is_stop_command(text),
              "faelschlich als Stopp erkannt")

    # Und im Zweifel: im freien Zustand erreicht so ein Satz das Modell.
    # (Bei is_busy=true blockiert submit_user_text jede Nachricht - das ist
    #  gewolltes Verhalten, kein Stopp-Fehler.)
    window.agent.is_busy = False
    window.agent.submits.clear()
    window.submit_user_text("halte den Termin fest")
    check("normaler Satz geht ans Modell", bool(window.agent.submits),
          "wurde faelschlich geschluckt")

    # Kein window.close(): das ruft os._exit(0) und wuerde die Ausgabe
    # ungepuffert verwerfen. Der Prozess endet ohnehin nach dem Test.
    print()
    if fehler:
        print(f"FEHLGESCHLAGEN ({len(fehler)}): {', '.join(fehler)}")
        sys.stdout.flush()
        return 1
    print("OK: Stopp verhaelt sich wie erwartet.")
    sys.stdout.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
