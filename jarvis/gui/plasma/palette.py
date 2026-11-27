"""Farben und Maße der Plasmakern-Oberfläche.

Ein Ort für alle Werte: Wer das Theme anpassen will, ändert nur diese Datei.
Das Schema ist bewusst reduziert - tiefes Schwarz, warmes Amber/Orange.
"""
from __future__ import annotations

# ---- Grundflächen -------------------------------------------------------
C_BG = "#050403"            # Fensterhintergrund, fast schwarz
C_BG_GLOW = "#1a0d03"       # äußerer Schein um den Kern
C_PANEL = "#0b0805"         # Flächen von Karten/Leisten

# ---- Amber-Skala --------------------------------------------------------
C_AMBER_HOT = "#ffe9c2"     # Kernmitte, helle Spitzen
C_AMBER = "#ff9a2e"         # Hauptfarbe des Plasmas
C_AMBER_MID = "#e8761a"     # Ringe, Verläufe
C_AMBER_DEEP = "#8a3d05"    # Außenkante, Schatten
C_AMBER_DIM = "#c98a4e"     # Text sekundär
C_AMBER_FAINT = "#6b4a2a"   # Text tertiär, Rasterlinien

# ---- Text ---------------------------------------------------------------
C_TEXT = "#f6ead9"
C_TEXT_DIM = "#c9a678"
C_TEXT_MUTED = "#8a6c4a"

# ---- Status -------------------------------------------------------------
C_OK = "#ffc46b"
C_WARN = "#ff7a3c"
C_ERR = "#ff5a4a"

# ---- Maße ---------------------------------------------------------------
GAP_XS = 4
GAP_SM = 8
GAP_MD = 14
GAP_LG = 22
RADIUS_SM = 8
RADIUS_MD = 14
RADIUS_LG = 22

# Anteile der Fensterfläche
CORE_SIZE_RATIO = 0.46      # Durchmesser des Kerns im Verhältnis zur kleineren Seite
STATUS_TOP_MARGIN = 22
BOTTOM_BAR_HEIGHT = 52
BOTTOM_BAR_MARGIN = 26
DRAWER_WIDTH = 430
MINDMAP_AUTO_COLLAPSE_MS = 10_000


def rgba(hex_color: str, alpha: int) -> str:
    """``#rrggbb`` + Alpha (0-255) als ``rgba(...)`` für Qt-Stylesheets."""
    h = hex_color.lstrip("#")
    r, g, b = int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)
    return f"rgba({r}, {g}, {b}, {max(0, min(255, int(alpha)))})"
