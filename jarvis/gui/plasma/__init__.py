"""Modulare Plasmakern-Oberfläche.

Bausteine:
    palette    Farben und Maße an einer Stelle
    core       PlasmaCore - der zentrale, atmende Kern
    mindmap    MindMap   - Äste, die auf Intent aus dem Kern wachsen
    radial     RadialMenu- Schnellmenü rund um den Kern
    stage      JarvisStage - Komposition aus allem plus Eingabe und Verlauf
"""
from __future__ import annotations

__all__ = ["JarvisStage", "MindMap", "PlasmaCore", "RadialMenu"]


def __getattr__(name: str):
    """Schwere Widgets erst beim Zugriff laden (schneller Start)."""
    from importlib import import_module

    targets = {
        "JarvisStage": ("jarvis.gui.plasma.stage", "JarvisStage"),
        "PlasmaCore": ("jarvis.gui.plasma.core", "PlasmaCore"),
        "MindMap": ("jarvis.gui.plasma.mindmap", "MindMap"),
        "RadialMenu": ("jarvis.gui.plasma.radial", "RadialMenu"),
    }
    target = targets.get(name)
    if target is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    value = getattr(import_module(target[0]), target[1])
    globals()[name] = value
    return value
