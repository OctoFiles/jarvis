"""Aufgabenbezogene Modellwahl fuer Jarvis (Schritt 12).

Idee aus Open-Source-Projekten, unabhaengig und ohne neue Abhaengigkeiten
nachgebaut (kein Code kopiert):
- sharith45/atlas-Assistant (Commit 2401b63), core/config.py: Rollen wie
  ``memory_cortex`` nutzen bewusst ein kleineres Modell, waehrend der Chat das
  Hauptmodell behaelt. core/relevo_de_modelo.py pausiert gesaettigte Modelle.
- VORNEX-01/JARVIS-VORNEX (Commit 6c0545c), core/gemini.py: getrennte
  FAST/SMART-Leitern sowie ein Cooldown pro Modell nach 429/Quota.

Die Heuristik ist absichtlich konservativ: Nur klar als leicht erkennbare
Modelle werden fuer Nebenaufgaben (z.B. Verlaufs-Zusammenfassung) bevorzugt.
Unbekannte Namen bleiben in der konfigurierten Reihenfolge. Das Hauptmodell
fuer normale Agenten-Anfragen bleibt unveraendert zuerst.
"""
from __future__ import annotations

import re
from typing import Callable, Iterable, List, Optional

TASK_MAIN = "main"
TASK_AUXILIARY = "auxiliary"

_TASK_ALIASES = {
    "main": TASK_MAIN,
    "default": TASK_MAIN,
    "chat": TASK_MAIN,
    "agent": TASK_MAIN,
    "auxiliary": TASK_AUXILIARY,
    "aux": TASK_AUXILIARY,
    "summary": TASK_AUXILIARY,
    "fast": TASK_AUXILIARY,
}

# Kleine/guenstige Modellfamilien, die in freien Kontingenten oft länger
# verfuegbar sind als das grosse Hauptmodell.
_LIGHTWEIGHT_TOKENS = frozenset({
    "lite", "mini", "nano", "haiku", "small", "fast", "tiny", "micro",
})
_SIZE_TOKEN_RE = re.compile(r"^(?:[1-9]|[12][0-9]|3[0-2])b$")


def normalize_task(task: Optional[str]) -> str:
    """Mappt Aufgaben-Aliase auf ``main`` oder ``auxiliary``."""
    key = str(task or "").strip().lower()
    return _TASK_ALIASES.get(key, TASK_MAIN)


def is_lightweight_model(model: str) -> bool:
    """True fuer klar erkennbare kleine/guenstige Modelle.

    Erkannt werden Namensbestandteile wie ``flash-lite``, ``mini``, ``nano``,
    ``haiku``, ``small``, ``fast`` sowie kleine Parameterangaben (1b-32b).
    Alles andere gilt als vollwertiges Modell.
    """
    name = str(model or "").strip().lower()
    if not name:
        return False
    tokens = {part for part in re.split(r"[^a-z0-9]+", name) if part}
    if tokens & _LIGHTWEIGHT_TOKENS:
        return True
    return any(_SIZE_TOKEN_RE.match(part) for part in tokens)


def _dedupe(models: Iterable[str]) -> List[str]:
    seen = set()
    result: List[str] = []
    for raw in models:
        name = str(raw or "").strip()
        if not name or name in seen:
            continue
        seen.add(name)
        result.append(name)
    return result


def ordered_candidates(
    primary: str,
    fallbacks: Iterable[str] = (),
    *,
    task: Optional[str] = TASK_MAIN,
    is_cooled: Optional[Callable[[str], bool]] = None,
) -> List[str]:
    """Liefert die Modell-Reihenfolge fuer eine Aufgabe.

    - ``main``: Hauptmodell zuerst, danach die Fallbacks in Reihenfolge.
    - ``auxiliary``: leichte Modelle zuerst (stabile Reihenfolge), danach die
      uebrigen. So schonen Zusammenfassungen das Tageslimit des Hauptmodells.
    - ``is_cooled``: gerade gesperrte Modelle werden uebersprungen, solange
      mindestens ein anderes uebrig bleibt; sonst bleibt der erste Kandidat
      als letzter Versuch stehen.
    """
    route = normalize_task(task)
    models = _dedupe([primary, *fallbacks])
    if route == TASK_AUXILIARY:
        light = [m for m in models if is_lightweight_model(m)]
        light_set = set(light)
        rest = [m for m in models if m not in light_set]
        models = light + rest
    if is_cooled is not None:
        alive = [m for m in models if not is_cooled(m)]
        return alive or models[:1]
    return models
