"""Tests fuer den Ressourcen-Waechter (RAM / GPU-Temperatur).

Der Waechter warnt einmal pro Ueberschreitung, nicht bei jeder Messung:
Hysterese + Cooldown. Ohne das wuerde Jarvis bei 91 % RAM jede Minute
"Arbeitsspeicher voll" sagen.

    venv\\Scripts\\python.exe tests\\test_resource_watch.py
"""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from jarvis.tools.system_guardian import ResourceWatch, SystemGuardian


def test_limits() -> None:
    watch = ResourceWatch(ram_percent=90, gpu_temp=83, cooldown=300, margin=3)

    # Unter den Grenzen: nichts.
    assert watch.check(100.0, ram_percent=50, gpu_temps=[60], cpu_temp=65) == []

    # Einmal ueber der Grenze: genau eine Warnung, mit Wert im Text.
    msgs = watch.check(200.0, ram_percent=95, gpu_temps=[70], cpu_temp=70)
    assert len(msgs) == 1, msgs
    assert "95" in msgs[0] and "Arbeitsspeicher" in msgs[0], msgs[0]

    # Gleiche Lage kurz danach: kein Dauerfeuer.
    assert watch.check(260.0, ram_percent=95) == []
    assert watch.check(400.0, ram_percent=94) == []

    # Nach dem Cooldown darf wieder gewarnt werden.
    msgs = watch.check(600.0, ram_percent=96)
    assert len(msgs) == 1, msgs

    # Deutlich darunter -> als erledigt markiert, naechster Anstieg warnt sofort.
    assert watch.check(700.0, ram_percent=60) == []
    msgs = watch.check(720.0, ram_percent=91)
    assert len(msgs) == 1, msgs

    # Pendeln um die Grenze (91 -> 89 -> 91) warnt NICHT erneut: 89 liegt
    # innerhalb der Hysterese (90 - 3 = 87), die Warnung gilt weiter.
    assert watch.check(730.0, ram_percent=89) == []
    assert watch.check(740.0, ram_percent=91) == []


def test_default_cooldown() -> None:
    """Ohne Angabe: 30 Minuten. Sonst mahnt Jarvis im Dauerbetrieb."""
    assert ResourceWatch().cooldown == 1800.0
    assert ResourceWatch().ram_percent == 95

    watch = ResourceWatch(ram_percent=95)
    assert watch.check(0.0, ram_percent=96)
    assert watch.check(60.0, ram_percent=96) == []
    assert watch.check(1799.0, ram_percent=97) == []
    assert watch.check(1800.0, ram_percent=97), "nach 30 min darf wieder gewarnt werden"


def test_gpu_and_cpu() -> None:
    watch = ResourceWatch(ram_percent=99, gpu_temp=83, cpu_temp=90, cooldown=300)
    msgs = watch.check(10.0, ram_percent=50, gpu_temps=[60, 85], cpu_temp=91)
    assert len(msgs) == 2, msgs
    texts = " ".join(msgs)
    assert "Grafikkarte" in texts and "85" in texts, msgs
    assert "Prozessor" in texts and "91" in texts, msgs

    # Keine Messwerte (keine NVIDIA-Karte, kein Temperatursensor): still.
    assert ResourceWatch().check(10.0, ram_percent=None, gpu_temps=[], cpu_temp=None) == []


def test_guardian_emits() -> None:
    """Guardian-Messrunde sendet die Warnung ueber das Signal."""
    guard = SystemGuardian(
        resource_watch=ResourceWatch(ram_percent=90, gpu_temp=83),
        resource_interval=60,
    )
    guard._read_metrics = lambda: (95.0, [84.0], None)   # feste Messwerte
    seen: list[str] = []
    guard.resource_warning.connect(seen.append)

    guard._resource_round(1000.0)
    assert len(seen) == 2, seen
    assert any("Arbeitsspeicher" in m for m in seen)
    assert any("Grafikkarte" in m for m in seen)

    # Zweite Runde innerhalb des Cooldowns: nichts Neues.
    guard._resource_round(1010.0)
    assert len(seen) == 2, seen

    # Ohne Waechter (Einstellung aus) passiert gar nichts.
    quiet = SystemGuardian(resource_watch=None)
    quiet._read_metrics = lambda: (99.0, [99.0], 99.0)
    quiet_seen: list[str] = []
    quiet.resource_warning.connect(quiet_seen.append)
    quiet._resource_round(5.0)
    assert quiet_seen == [], quiet_seen


def main() -> int:
    test_limits()
    test_default_cooldown()
    test_gpu_and_cpu()
    test_guardian_emits()
    print("OK: Ressourcen-Waechter warnt einmal pro Ueberschreitung")
    return 0


if __name__ == "__main__":
    ergebnis = main()
    sys.stdout.flush()
    os._exit(ergebnis)
