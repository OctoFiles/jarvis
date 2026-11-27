"""Icons fuer alle Aktionen der Oberflaeche.

Alle Symbole kommen aus der Windows-Icon-Schrift (Segoe Fluent Icons, auf
Windows 10 als Segoe MDL2 Assets vorhanden). Das hat drei Vorteile:

* keine Bilddateien, keine Lizenzfragen, keine Skalierungsprobleme,
* dieselbe Strichstaerke wie die uebrige Oberflaeche,
* die Farbe wird beim Zeichnen gesetzt, also passt jedes Icon zum Theme.

``icon()`` liefert ein ``QIcon`` mit zwei Bildern: normal (amber) und
"checked" (hell) - so faerbt sich ein Knopf im gedrueckten Zustand mit,
ohne dass der Aufrufer etwas nachbauen muss.
"""
from __future__ import annotations

from functools import lru_cache

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QFont, QIcon, QPainter, QPixmap

from jarvis.gui.plasma.palette import C_AMBER, C_AMBER_HOT, C_AMBER_MID

# Reihenfolge = Vorliebe. Windows 11 hat Fluent Icons, Windows 10 MDL2.
FONT_FAMILIES = ("Segoe Fluent Icons", "Segoe MDL2 Assets", "Segoe UI Symbol")

# Semantischer Name -> Codepunkt. Namen beschreiben die Aktion, nicht das
# Bild: wird ein Symbol getauscht, aendert sich nur diese Tabelle.
GLYPHS: dict[str, str] = {
    "mic": "\ue720",
    "volume": "\ue767",
    "mute": "\ue74f",
    "stop": "\ue71a",
    "gear": "\ue713",
    "trash": "\ue74d",
    "send": "\ue724",
    "up": "\ue70e",
    "down": "\ue70d",
    "close": "\ue711",
    "copy": "\ue8c8",
    "save": "\ue74e",
    "refresh": "\ue72c",
    "check": "\ue73e",
    "open": "\ue8e5",
    "play": "\ue768",
    "info": "\ue946",
    "moon": "\ue708",
    "chart": "\ue9d9",
    "search": "\ue721",
    "doc": "\ue8a5",
    "folder": "\ue8b7",
    "download": "\ue896",
    "help": "\ue9ce",
    "person": "\ue77b",
    "monitor": "\ue7f4",
    "activity": "\ue9d2",
}

# Welche Aktion gehoert zu welchem Ast der Mindmap?
BRANCH_ICONS: dict[str, str] = {
    "system": "monitor",
    "files": "folder",
    "memory": "doc",
    "research": "search",
    "media": "play",
    "aktion": "gear",
}


def available() -> bool:
    """Ist eine der Icon-Schriften installiert?"""
    from PySide6.QtGui import QFontDatabase

    families = set(QFontDatabase.families())
    return any(name in families for name in FONT_FAMILIES)


def font(size: int) -> QFont:
    """Icon-Schrift in der gewuenschten Pixelgroesse (mit Fallback-Kette)."""
    face = QFont()
    face.setFamilies(list(FONT_FAMILIES))
    face.setPixelSize(max(6, int(size)))
    return face


def glyph(name: str, fallback: str = "\u25cf") -> str:
    """Codepunkt zu einem Namen (``fallback`` bei unbekanntem Namen)."""
    return GLYPHS.get(name, fallback)


def pixmap(name: str, size: int = 18, color: str = C_AMBER,
           dpr: float = 2.0) -> QPixmap:
    """Zeichnet ein Icon als Pixmap in der gewuenschten Farbe."""
    px = max(8, int(size))
    pm = QPixmap(int(px * dpr), int(px * dpr))
    pm.setDevicePixelRatio(dpr)
    pm.fill(Qt.transparent)
    painter = QPainter(pm)
    painter.setRenderHint(QPainter.Antialiasing, True)
    painter.setRenderHint(QPainter.TextAntialiasing, True)
    painter.setPen(QColor(color))
    painter.setFont(font(px))
    painter.drawText(QRectF(0, 0, px, px), Qt.AlignCenter, glyph(name))
    painter.end()
    return pm


@lru_cache(maxsize=256)
def icon(name: str, size: int = 18, color: str = C_AMBER,
         checked_color: str = C_AMBER_HOT) -> QIcon:
    """QIcon mit Normal- und Gedrueckt-Zustand (fuer checkable Buttons)."""
    result = QIcon()
    result.addPixmap(pixmap(name, size, color), QIcon.Normal, QIcon.Off)
    result.addPixmap(pixmap(name, size, checked_color), QIcon.Normal, QIcon.On)
    result.addPixmap(pixmap(name, size, C_AMBER_MID), QIcon.Disabled, QIcon.Off)
    return result


def apply(button, name: str, size: int = 18, color: str = C_AMBER,
          checked_color: str = C_AMBER_HOT) -> None:
    """Setzt Icon und Icon-Groesse auf einen Knopf (oder ein QAction)."""
    from PySide6.QtCore import QSize

    button.setIcon(icon(name, size, color, checked_color))
    if hasattr(button, "setIconSize"):
        button.setIconSize(QSize(size, size))
