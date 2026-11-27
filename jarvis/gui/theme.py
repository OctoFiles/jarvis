"""Jarvis – Design-System & Theme.

Ein einziges Stylesheet fuer die komplette Desktop-Oberflaeche.

Design-Sprache
--------------
Mischung aus drei Zitaten:

1. Iron-Man-HUD  –technische, sehr dunkle Flaechen, HUD-Cyan als Akzent,
                    Ecken-Klammern und feine technische Kanten (siehe
                    jarvis_style.draw_hud_frame).
2. Glassmorphism  – milchglasige Panels mit weichem Rand, leicht
                    transparent, klare Zwei-Stufen-Hierarchie.
3. Apple-artig   – viel Weissraum, kleine Schrift fuer Neb Info,
                    ruhige Typografie, wenige, klar erkennbare
                    Akzent-Flaechen, grosszuegige Radien.

Farb-Tokens (siehe C_* weiter unten) – ueberall im Projekt identisch
verwendet, damit Hintergrund, Panels, Chat und Dialoge zusammenpassen.

Die Tonwerte entsprechen ``gui/plasma/palette.py``: tiefes Schwarz mit
warmem Amber als einzigem Akzent. Wer die Optik aendert, aendert hier.
"""

from __future__ import annotations

# ---------------------------------------------------------------------------
# Design-Tokens
# ---------------------------------------------------------------------------

# Flaechen (dunkel -> hell)
C_BASE = "#050403"        # Fenster-Grund
C_SURFACE = "#0b0805"    # Panel
C_RAISED = "#140c05"     # gehobenes Element (Eingabefeld, Karte)
C_HOVER = "#1d1108"      # Hover
C_LINE = "#24160c"       # feine Trennlinie
C_LINE_STRONG = "#4a2a10"  # betonte Kante / Fokus

# Text
C_TEXT = "#f6ead9"       # primaer
C_TEXT_DIM = "#c9a678"   # sekundaer
C_TEXT_MUTED = "#8a6c4a"  # tertiaer, Labels

# Akzent (Amber-Plasma) + Verlauf
C_ACCENT = "#ff9a2e"
C_ACCENT_BRIGHT = "#ffb45c"
C_ACCENT_GLOW = "#ffe9c2"
C_ACCENT_DEEP = "#8a3d05"

# Semantik
C_OK = "#ffc46b"
C_WARN = "#ff7a3c"
C_ERR = "#ff5a4a"


def rgba(hex_color: str, alpha: int) -> str:
    """``#rrggbb`` + Deckkraft als ``rgba(...)`` fuer Qt-Stylesheets.

    Damit stehen auch transparente Flaechen auf den Tokens und nicht auf
    fest eingetragenen RGB-Werten.
    """
    h = hex_color.lstrip("#")
    r, g, b = int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)
    return f"rgba({r}, {g}, {b}, {max(0, min(255, int(alpha)))})"

# Radii / Abstände (einheitlich im ganzen Projekt)
RADIUS_SM = 6
RADIUS_MD = 10
RADIUS_LG = 14

# ---------------------------------------------------------------------------
# Layout-Konstanten fuer Python-Code
# ---------------------------------------------------------------------------

GAP_XS = 4
GAP_SM = 8
GAP_MD = 14
GAP_LG = 22
GAP_XL = 32

SIDEBAR_WIDTH = 288
HEADER_HEIGHT = 72

# ---------------------------------------------------------------------------
# Assets
# ---------------------------------------------------------------------------

import os as _os

_ASSETS = _os.path.join(_os.path.dirname(_os.path.abspath(__file__)), "assets")


def _asset_url(name: str) -> str:
    """Absoluter Pfad als QSS-URL.

    Backslashes zu Slash, Leerzeichen bleiben stehen: der Pfad steht in
    Anfuehrungszeichen, damit Qt ihn komplett liest. Prozentkodierung
    (``%20``) dekodiert Qt beim QSS-Bild **nicht** - der Frame bleibt
    dann leer, obwohl die Datei existiert.
    """
    return _os.path.join(_ASSETS, name).replace("\\", "/")


_COMBO_ARROW = _asset_url("arrow_down.svg")
_SPIN_UP = _asset_url("arrow_up.svg")
_SPIN_DOWN = _asset_url("arrow_down_sm.svg")

# ---------------------------------------------------------------------------
# Stylesheet
# ---------------------------------------------------------------------------

DARK_STYLESHEET = f"""
/* ===================================================================
   Basis
   =================================================================== */
* {{
    outline: none;
    font-family: 'Segoe UI Variable Text', 'Segoe UI', 'Inter', sans-serif;
}}

QWidget {{
    background-color: transparent;
    color: {C_TEXT};
    font-size: 10pt;
}}

QMainWindow, QDialog {{
    background-color: {C_BASE};
}}

QWidget#centralDark {{
    background-color: {C_BASE};
}}

QToolTip {{
    background-color: {C_RAISED};
    color: {C_TEXT};
    border: 1px solid {C_LINE_STRONG};
    border-radius: {RADIUS_SM}px;
    padding: 6px 10px;
    font-size: 9pt;
}}

/* Trennlinien als Rahmen */
QFrame[frameShape="4"] {{ color: {C_LINE}; }}
QFrame[frameShape="5"] {{ color: {C_LINE}; }}

/* ===================================================================
   Header
   =================================================================== */
QFrame#header {{
    background-color: {rgba(C_BASE, 232)};
    border-bottom: 1px solid {C_LINE};
}}

QLabel#appTitle {{
    background: transparent;
    color: {C_TEXT};
    font-size: 19pt;
    font-weight: 600;
    letter-spacing: 6px;
}}
QLabel#appSubtitle {{
    background: transparent;
    color: {C_TEXT_MUTED};
    font-size: 7.5pt;
    font-weight: 600;
    letter-spacing: 3px;
}}

/* Status-Text (rechts im Header) */
QLabel#connDot {{
    background: transparent;
    font-size: 11pt;
}}
QLabel#connText {{
    background: transparent;
    color: {C_TEXT_DIM};
    font-size: 9pt;
    letter-spacing: 0.3px;
}}
/* Hinweis: QLabel kennt kein elide im QSS. Gekuerzt wird deshalb ueber
   setMaximumWidth/setSizePolicy in main_window; der volle Text steht
   als Tooltip. */

/* Info-Chip */
QFrame#chip {{
    background-color: {rgba(C_ACCENT, 22)};
    border: 1px solid {C_LINE};
    border-radius: {RADIUS_SM}px;
}}
QFrame#chip QLabel {{
    background: transparent;
    color: {C_TEXT_MUTED};
    font-size: 7.5pt;
    font-weight: 700;
    letter-spacing: 1.4px;
}}
QLabel#chipValue {{
    color: {C_ACCENT_BRIGHT};
    font-size: 8.5pt;
    font-weight: 600;
    letter-spacing: 0.2px;
}}

/* ===================================================================
   Seiten-Spalten
   =================================================================== */
QFrame#sidebar {{
    background-color: {rgba(C_BASE, 200)};
    border: 1px solid {C_LINE};
    border-radius: {RADIUS_LG}px;
}}
QFrame#centerOverlay {{
    background: transparent;
    border: none;
}}
QFrame#hero {{
    background: transparent;
    border: none;
}}
QLabel#heroStatus {{
    background: transparent;
    color: {C_ACCENT_BRIGHT};
    font-size: 10.5pt;
    font-weight: 500;
    letter-spacing: 1.2px;
}}
/* Hinweis im Ruhemodus: leise, damit er den Orb nicht ueberlagert. */
/* Hinweis im Ruhemodus: dezent, aber ueber dem dunklen GIF noch
   lesbar - daher eine eigene Kapsel statt reinem Text. */
QLabel#zenHint {{
    background-color: {rgba(C_BASE, 210)};
    color: {C_TEXT_DIM};
    border: 1px solid {C_LINE};
    border-radius: {RADIUS_SM}px;
    padding: 6px 14px;
    font-size: 8pt;
    letter-spacing: 0.6px;
}}

/* ===================================================================
   Buttons
   =================================================================== */
QPushButton {{
    background-color: {C_RAISED};
    color: {C_TEXT_DIM};
    border: 1px solid {C_LINE};
    border-radius: {RADIUS_SM}px;
    padding: 9px 18px;
    font-size: 9.5pt;
    font-weight: 500;
    letter-spacing: 0.4px;
}}
QPushButton:hover {{
    background-color: {C_HOVER};
    color: {C_TEXT};
    border-color: {C_LINE_STRONG};
}}
QPushButton:pressed {{
    background-color: {C_SURFACE};
    color: {C_ACCENT_BRIGHT};
}}
QPushButton:focus {{
    border-color: {C_ACCENT};
}}
QPushButton:disabled {{
    background-color: {rgba(C_SURFACE, 120)};
    color: #5f452b;
    border-color: #1b120a;
}}

/* Primaer-Aktion */
QPushButton#sendButton {{
    background-color: {C_ACCENT};
    color: #1a0a02;
    font-weight: 700;
    border: 1px solid {C_ACCENT_BRIGHT};
    border-radius: {RADIUS_SM}px;
    padding: 9px 22px;
}}
QPushButton#sendButton:hover {{
    background-color: {C_ACCENT_BRIGHT};
    border-color: {C_ACCENT_GLOW};
}}
QPushButton#sendButton:pressed {{
    background-color: {C_ACCENT_DEEP};
    color: {C_ACCENT_GLOW};
    border-color: {C_ACCENT};
}}
QPushButton#sendButton:disabled {{
    background-color: {rgba(C_ACCENT, 40)};
    color: #6b4a2a;
    border-color: #2a1808;
}}

/* Icon-Buttons (Kopfzeile, Utility) */
QPushButton#iconButton {{
    background-color: {C_RAISED};
    color: {C_TEXT_DIM};
    border: 1px solid {C_LINE};
    border-radius: {RADIUS_SM}px;
    padding: 7px 12px;
    font-size: 10pt;
}}
QPushButton#iconButton:hover {{
    background-color: {C_HOVER};
    color: {C_ACCENT_BRIGHT};
    border-color: {C_LINE_STRONG};
}}
QPushButton#iconButton:checked {{
    background-color: {rgba(C_ACCENT, 40)};
    color: {C_ACCENT_BRIGHT};
    border-color: {C_ACCENT};
}}

/* Runde Icon-Buttons (Steuerung) */
QPushButton#roundButton {{
    background-color: {rgba(C_RAISED, 200)};
    color: {C_TEXT_DIM};
    border: 1px solid {C_LINE};
    border-radius: 19px;
    padding: 0px;
    font-size: 14pt;
}}
QPushButton#roundButton:hover {{
    background-color: {C_HOVER};
    color: {C_TEXT};
    border-color: {C_ACCENT};
}}
QPushButton#roundButton:checked {{
    background-color: {rgba(C_ACCENT, 70)};
    color: {C_ACCENT_GLOW};
    border-color: {C_ACCENT_BRIGHT};
}}
QPushButton#roundButton:disabled {{
    color: #5c4026;
    border-color: #1b120a;
}}

/* Mikrofon (Hauptaktion) */
QPushButton#micButton {{
    background-color: {C_RAISED};
    border: 1px solid {C_LINE};
    border-radius: 27px;
    font-size: 19pt;
    color: {C_TEXT_DIM};
}}
QPushButton#micButton:hover {{
    border-color: {C_ACCENT};
    color: {C_ACCENT_BRIGHT};
    background-color: {C_HOVER};
}}
QPushButton#micButton:checked {{
    background-color: {rgba(C_ACCENT, 90)};
    border: 1px solid {C_ACCENT_BRIGHT};
    color: {C_ACCENT_GLOW};
}}

/* Kleine Pillen (Filter, Tags) */
QPushButton#pillButton {{
    background-color: {rgba(C_RAISED, 140)};
    border: 1px solid {C_LINE};
    border-radius: {RADIUS_SM}px;
    padding: 4px 11px;
    font-size: 8pt;
    color: {C_TEXT_MUTED};
    letter-spacing: 0.6px;
}}
QPushButton#pillButton:hover {{
    border-color: {C_ACCENT};
    color: {C_TEXT};
}}
QPushButton#pillButton:checked {{
    background-color: {rgba(C_ACCENT, 60)};
    border: 1px solid {C_ACCENT};
    color: {C_ACCENT_BRIGHT};
}}

/* ===================================================================
   Eingabe
   Die Schale selbst wird von jarvis_style.HudFrame gezeichnet; das
   QSS deckt nur ab, falls sie als reines QFrame benutzt wird.
   =================================================================== */
QFrame#inputShell {{
    background-color: {rgba(C_SURFACE, 235)};
    border: 1px solid {C_LINE_STRONG};
    border-radius: {RADIUS_MD}px;
}}
QFrame#inputShell[focused="true"] {{
    border: 1px solid {C_ACCENT};
}}

/* Das Eingabefeld sitzt in einer gezeichneten Schale (HudFrame) und
   bleibt deshalb selbst transparent - sonst waere der Rahmen doppelt. */
QLineEdit#inputField {{
    background-color: transparent;
    border: none;
    border-radius: {RADIUS_SM}px;
    padding: 11px 8px;
    font-size: 11pt;
    color: {C_TEXT};
    selection-background-color: {C_ACCENT};
    selection-color: #1a0a02;
}}
QLineEdit#inputField:focus {{
    border: none;
}}
QLineEdit#inputField::placeholder {{
    color: #7a5230;
}}

/* ===================================================================
   Denkprozess
   =================================================================== */
QFrame#thoughtBar {{
    background-color: transparent;
    border: none;
}}
QLabel#sectionLabelThin {{
    background: transparent;
    color: {C_TEXT_MUTED};
    font-size: 8.5pt;
    font-weight: 600;
    letter-spacing: 1.6px;
}}
QPlainTextEdit#thoughtPanel {{
    background-color: {rgba(C_BASE, 230)};
    border: 1px solid {C_LINE};
    border-radius: {RADIUS_MD}px;
    color: {C_TEXT_DIM};
    font-size: 9pt;
    padding: 12px;
    /* Begrenzt: der Denkprozess ist eine Nebeninformation und darf den
       Chat nicht auf einen schmalen Streifen zusammenpressen. */
    max-height: 118px;
    min-height: 72px;
}}
QPlainTextEdit#thoughtPanel::placeholder {{
    color: #6b4a2a;
}}

/* ===================================================================
   Chat
   =================================================================== */
QScrollArea {{ background: transparent; border: none; }}
QWidget#chatContainer {{ background-color: transparent; }}

QLabel#bubbleTextUser {{
    color: #fff3dc;
    font-size: 10.5pt;
    background: transparent;
}}
QLabel#bubbleTextJarvis {{
    color: {C_TEXT};
    font-size: 11pt;
    font-weight: 400;
    background: transparent;
}}
QLabel#bubbleName {{
    color: {C_TEXT_MUTED};
    font-size: 7.5pt;
    font-weight: 700;
    letter-spacing: 1.4px;
    background: transparent;
}}
QLabel#bubbleTime {{
    color: {C_TEXT_MUTED};
    font-size: 7.5pt;
    background: transparent;
}}
QLabel#avatarJarvis {{
    background-color: {C_RAISED};
    border: 1px solid {C_ACCENT};
    border-radius: 17px;
    color: {C_ACCENT_BRIGHT};
    font-size: 14pt;
}}
QLabel#avatarUser {{
    background-color: {C_RAISED};
    border: 1px solid {C_LINE_STRONG};
    border-radius: 17px;
    color: {C_TEXT_DIM};
    font-size: 14pt;
}}
/* Systemzeilen: dezente, gerundete Kapsel in der Mitte des Verlaufs.
   Die Textfarbe haengt an der Kapsel, damit beide Zustaende (Hinweis
   und Fehler) dieselbe Quelle teilen. */
QFrame#systemPill {{
    background-color: {rgba(C_TEXT_DIM, 20)};
    border: 1px solid {rgba(C_TEXT_DIM, 40)};
    border-radius: {RADIUS_SM}px;
}}
QFrame#systemPill QLabel {{
    color: {C_TEXT_MUTED};
    font-size: 8.5pt;
    background: transparent;
    border: none;
}}
QFrame#errorPill {{
    background-color: {rgba(C_ERR, 26)};
    border: 1px solid {rgba(C_ERR, 66)};
    border-radius: {RADIUS_SM}px;
}}
QFrame#errorPill QLabel {{
    color: {C_ERR};
    font-size: 8.5pt;
    font-weight: 600;
    background: transparent;
    border: none;
}}
QPushButton#copyButton {{
    background: transparent;
    border: 1px solid transparent;
    border-radius: 4px;
    color: {C_TEXT_MUTED};
    font-size: 8pt;
    letter-spacing: 0.8px;
    padding: 2px 8px;
}}
QPushButton#copyButton:hover {{
    color: {C_ACCENT_BRIGHT};
    border-color: {C_LINE_STRONG};
    background-color: {rgba(C_ACCENT, 25)};
}}

/* ===================================================================
   Scrollbars
   =================================================================== */
QScrollBar:vertical {{
    background: transparent;
    width: 10px;
    margin: 2px;
}}
QScrollBar::handle:vertical {{
    background: {C_LINE};
    border-radius: 4px;
    min-height: 36px;
}}
QScrollBar::handle:vertical:hover {{ background: {C_ACCENT}; }}
QScrollBar:horizontal {{
    background: transparent;
    height: 10px;
    margin: 2px;
}}
QScrollBar::handle:horizontal {{
    background: {C_LINE};
    border-radius: 4px;
    min-width: 36px;
}}
QScrollBar::handle:horizontal:hover {{ background: {C_ACCENT}; }}
QScrollBar::add-line, QScrollBar::sub-line {{ width: 0; height: 0; border: none; }}
QScrollBar::add-page, QScrollBar::sub-page {{ background: transparent; }}

/* ===================================================================
   Formular-Elemente (Einstellungen)
   =================================================================== */
QGroupBox {{
    background-color: {rgba(C_SURFACE, 190)};
    border: 1px solid {C_LINE};
    border-radius: {RADIUS_MD}px;
    margin-top: 22px;
    padding: 18px 16px 16px 16px;
    font-weight: 600;
}}
QGroupBox::title {{
    subcontrol-origin: margin;
    left: 16px;
    padding: 0 8px;
    color: {C_ACCENT_BRIGHT};
    font-size: 9.5pt;
    font-weight: 600;
    letter-spacing: 1.6px;
}}

QLabel {{ color: {C_TEXT_DIM}; background: transparent; }}

QLineEdit, QSpinBox, QDoubleSpinBox, QPlainTextEdit {{
    background-color: {C_RAISED};
    border: 1px solid {C_LINE};
    border-radius: {RADIUS_SM}px;
    padding: 7px 10px;
    color: {C_TEXT};
    selection-background-color: {C_ACCENT};
    selection-color: #1a0a02;
}}
QLineEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus {{
    border-color: {C_ACCENT};
}}
QLineEdit::placeholder {{ color: #7a5230; }}

/* Spinbox-Knoepfe: Flaeche umstylen und die Glyphen als SVG setzen.
   Ohne eigenes image zeichnet Qt je nach System ein zusaetzliches
   Zeichen, das sich mit dem Fusion-Pfeil ueberlagert. */
QSpinBox::up-button, QDoubleSpinBox::up-button,
QSpinBox::down-button, QDoubleSpinBox::down-button {{
    background-color: transparent;
    border: none;
    width: 18px;
}}
QSpinBox::up-button:hover, QDoubleSpinBox::up-button:hover,
QSpinBox::down-button:hover, QDoubleSpinBox::down-button:hover {{
    background-color: {C_HOVER};
    border-radius: 3px;
}}
QSpinBox::up-arrow, QDoubleSpinBox::up-arrow {{
    image: url("{_SPIN_UP}");
    width: 8px; height: 5px;
}}
QSpinBox::down-arrow, QDoubleSpinBox::down-arrow {{
    image: url("{_SPIN_DOWN}");
    width: 8px; height: 5px;
}}

QComboBox {{
    background-color: {C_RAISED};
    border: 1px solid {C_LINE};
    border-radius: {RADIUS_SM}px;
    padding: 7px 11px;
    /* Nicht auf min-width setzen: das erzwingt eine Mindestbreite und
       schneidet lange Eintraege in schmalen Spalten ab. */
    color: {C_TEXT};
}}
QComboBox:hover {{ border-color: {C_LINE_STRONG}; }}
QComboBox:focus {{ border-color: {C_ACCENT}; }}
QComboBox::drop-down {{
    border: none;
    width: 22px;
    subcontrol-origin: padding;
    subcontrol-position: center right;
}}
/* Eigener Pfeil statt der Plattform-Glyphe: dort wuerde sonst ein
   zweites Zeichen neben dem Fusion-Pfeil erscheinen. */
/* Combobox-Pfeil: Qt-QSS kennt keine "image: none"-Darstellung fuer
   Subcontrols, deshalb ueberlaesst die Regel die Glyphe komplett dem
   Stylesheet. Ein data-URI-SVG liefert auf jedem System dasselbe
   Dreieck und weicht der Fusion-Eigenzeichnung aus. */
QComboBox::down-arrow {{
    image: url("{_COMBO_ARROW}");
    width: 10px;
    height: 6px;
    margin-right: 8px;
}}
/* Editierbare Comboboxen (Modellname) brauchen etwas mehr Luft, sonst
   liegt der Text direkt am Pfeil. */
QComboBox[editable="true"] {{
    padding-right: 26px;
}}
QComboBox QAbstractItemView {{
    background-color: {C_RAISED};
    border: 1px solid {C_LINE_STRONG};
    border-radius: {RADIUS_SM}px;
    padding: 4px;
    color: {C_TEXT};
    selection-background-color: {rgba(C_ACCENT, 60)};
    selection-color: {C_TEXT};
    outline: none;
}}

QCheckBox, QRadioButton {{
    spacing: 10px;
    background: transparent;
    color: {C_TEXT_DIM};
}}
QCheckBox:hover, QRadioButton:hover {{ color: {C_TEXT}; }}
QCheckBox::indicator, QRadioButton::indicator {{
    width: 17px; height: 17px;
    border: 1px solid {C_LINE_STRONG};
    background: {C_RAISED};
}}
QCheckBox::indicator {{
    border-radius: 5px;
}}
QRadioButton::indicator {{
    border-radius: 9px;
}}
QCheckBox::indicator:hover, QRadioButton::indicator:hover {{
    border-color: {C_ACCENT};
}}
QCheckBox::indicator:checked {{
    background-color: {C_ACCENT};
    border-color: {C_ACCENT_BRIGHT};
    image: none;
}}
QRadioButton::indicator:checked {{
    background-color: {C_ACCENT};
    border: 1px solid {C_ACCENT_BRIGHT};
}}

QSlider::groove:horizontal {{
    height: 5px;
    background: {C_RAISED};
    border-radius: 2px;
}}
QSlider::sub-page:horizontal {{
    background: {C_ACCENT};
    border-radius: 2px;
}}
QSlider::handle:horizontal {{
    width: 15px; height: 15px;
    margin: -5px 0;
    border-radius: 7px;
    background: {C_ACCENT};
    border: 1px solid {C_ACCENT_GLOW};
}}
QSlider::handle:horizontal:hover {{ background: {C_ACCENT_BRIGHT}; }}

/* ===================================================================
   Dialoge
   =================================================================== */
QLabel#dialogTitle {{
    color: {C_TEXT};
    font-size: 15pt;
    font-weight: 600;
    letter-spacing: 0.5px;
}}
QLabel#dialogSubtitle {{
    color: {C_TEXT_MUTED};
    font-size: 8.5pt;
}}
QLabel#dialogHint {{
    color: {C_TEXT_MUTED};
    font-size: 8pt;
}}
QPushButton#primaryButton {{
    background-color: {C_ACCENT};
    color: #1a0a02;
    font-weight: 700;
    border: 1px solid {C_ACCENT_BRIGHT};
}}
QPushButton#primaryButton:hover {{
    background-color: {C_ACCENT_BRIGHT};
    border-color: {C_ACCENT_GLOW};
}}

/* ===================================================================
   Menues, Meldungen
   =================================================================== */
QMenu {{
    background-color: {C_RAISED};
    border: 1px solid {C_LINE_STRONG};
    border-radius: {RADIUS_SM}px;
    padding: 6px;
}}
QMenu::item {{
    padding: 7px 24px 7px 12px;
    border-radius: 4px;
    color: {C_TEXT_DIM};
}}
QMenu::item:selected {{
    background-color: {rgba(C_ACCENT, 55)};
    color: {C_TEXT};
}}
QMenu::separator {{
    height: 1px;
    background: {C_LINE};
    margin: 5px 8px;
}}

QMessageBox {{
    background-color: {C_SURFACE};
}}
QMessageBox QLabel {{
    background: transparent;
    color: {C_TEXT};
    font-size: 10.5pt;
}}

QDialogButtonBox QPushButton {{
    min-width: 104px;
    padding: 9px 18px;
}}
QDialogButtonBox QPushButton[accept="true"] {{
    background-color: {C_ACCENT};
    color: #1a0a02;
    font-weight: 700;
    border: 1px solid {C_ACCENT_BRIGHT};
}}
QDialogButtonBox QPushButton[accept="true"]:hover {{
    background-color: {C_ACCENT_BRIGHT};
}}

QStatusBar {{
    background: transparent;
    color: {C_TEXT_MUTED};
    border-top: 1px solid {C_LINE};
}}
"""
