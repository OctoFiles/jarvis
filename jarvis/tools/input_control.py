"""Tastatur- und Maussteuerung ueber PyAutoGUI."""
from __future__ import annotations

import time
from typing import Optional, Tuple

import pyperclip

from jarvis.utils.helpers import LazyModule

# pyautogui erst bei erster Nutzung laden (schnellerer App-Start).
pyautogui = LazyModule(
    "pyautogui",
    configure=lambda m: (setattr(m, "FAILSAFE", False),
                         setattr(m, "PAUSE", 0.02)),
)

VALID_BUTTONS = {"left", "right", "middle"}
MAX_TEXT_LEN = 5000

# Deutsche / umgangssprachliche Tastennamen -> pyautogui-Namen.
# Ohne Mapping schlaegt z.B. "Strg+Umschalt+E" oder "Bild auf" fehl,
# weil pyautogui KEYBOARD_KEYS nur englische Bezeichnungen kennt.
_KEY_ALIASES = {
    "strg": "ctrl", "steuerung": "ctrl", "control": "ctrl",
    "umschalt": "shift", "umschalttaste": "shift",
    "alternativ": "alt", "alttaste": "alt",
    "eingabetaste": "enter", "return": "enter", "enter": "enter",
    "rÃ¼cktaste": "backspace", "ruecktaste": "backspace", "backspace": "backspace",
    "entfernen": "delete", "entf": "delete", "delete": "delete",
    "einfÃ¼gen": "insert", "einfuegen": "insert", "insert": "insert",
    "pos1": "home", "anfang": "home", "home": "home",
    "ende": "end", "end": "end",
    "bild auf": "pageup", "seitenauf": "pageup", "page up": "pageup", "pageup": "pageup",
    "bild ab": "pagedown", "seiteab": "pagedown", "page down": "pagedown",
    "pagedown": "pagedown",
    "bildlauf auf": "pageup", "bildlauf ab": "pagedown",
    "esc": "escape", "escape": "escape",
    "tab": "tab", "tabulator": "tab",
    "leertaste": "space", "leer": "space", "space": "space",
    "feststelltaste": "capslock", "capslock": "capslock", "caps": "capslock",
    "hoch": "up", "oben": "up", "auf": "up", "pfeil hoch": "up", "up": "up",
    "runter": "down", "unten": "down", "ab": "down", "pfeil runter": "down",
    "down": "down",
    "links": "left", "pfeil links": "left", "left": "left",
    "rechts": "right", "pfeil rechts": "right", "right": "right",
    "druck": "printscreen", "print": "printscreen", "bildschirmtaste": "printscreen",
    "printscreen": "printscreen", "screenshot": "printscreen",
    "rollen": "scrolllock", "scroll": "scrolllock", "scrolllock": "scrolllock",
    "menÃ¼": "menu", "menue": "menu", "menu": "menu",
    "rÃ¼ckgÃ¤ngig": "z", "rueckgaengig": "z",
}
for _i in range(1, 13):
    _KEY_ALIASES[f"f{_i}"] = f"f{_i}"


def _normalize_key(part: str) -> str:
    """Uebersetzt einen Tastennamen (dt./engl.) in den pyautogui-Namen."""
    p = str(part or "").strip().lower()
    if not p:
        return p
    if p in _KEY_ALIASES:
        return _KEY_ALIASES[p]
    # Mehrwoerter synonym wie "bild auf" ohne Leerzeichen/Unterschied.
    compact = p.replace("_", " ").replace("-", " ")
    if compact in _KEY_ALIASES:
        return _KEY_ALIASES[compact]
    return p


def _screen_size() -> Tuple[int, int]:
    size = pyautogui.size()
    return int(size.width), int(size.height)


def _clamp_coord(x, y) -> Optional[Tuple[int, int]]:
    width, height = _screen_size()

    def clamp(value, maximum):
        return max(0, min(int(round(float(value))), maximum))

    try:
        return clamp(x, width - 1), clamp(y, height - 1)
    except (TypeError, ValueError):
        return None


def type_text(text) -> Tuple[bool, str]:
    text = str(text if text is not None else "")
    if not text.strip():
        return False, "Kein Text zum Eingeben angegeben."
    text = text[:MAX_TEXT_LEN]
    try:
        ascii_only = all(ord(ch) < 128 for ch in text)
        if ascii_only and len(text) <= 2:
            # Einzelne Zeichen sofort tippen (Enter, Buchstaben ...)
            pyautogui.write(text, interval=0.01)
        else:
            # Alles ab 3 Zeichen (oder mit Sonderzeichen) sofort per
            # Zwischenablage einfuegen statt zeichenweise - deutlich schneller
            # und zuverlaessiger (auch Umlaute/emojis).
            saved = ""
            try:
                saved = pyperclip.paste()
            except Exception:
                pass
            pyperclip.copy(text)
            pyautogui.hotkey("ctrl", "v")
            time.sleep(0.25)
            try:
                if saved:
                    pyperclip.copy(saved)
            except Exception:
                pass
        preview = text if len(text) <= 40 else text[:37] + "..."
        return True, f"Text wurde eingegeben: '{preview}'"
    except Exception as exc:
        return False, f"Texteingabe fehlgeschlagen: {exc}"


def press_key(combo) -> Tuple[bool, str]:
    combo = str(combo or "").strip().lower()
    parts = [p.strip() for p in combo.split("+") if p.strip()]
    if not parts:
        return False, "Keine Taste angegeben (z.B. 'enter' oder 'ctrl+s')."
    # Deutsche Namen uebersetzen (strg -> ctrl, ruecktaste -> backspace ...),
    # sonst schlagen alltaegliche Kombinationen fehl.
    parts = [_normalize_key(p) for p in parts]
    valid_keys = set(pyautogui.KEYBOARD_KEYS)
    # Einzelne Zeichen (auch Umlaute) immer zulassen - die stecken in
    # KEYBOARD_KEYS nur teilweise drin, pyautogui kann sie trotzdem.
    def known(p: str) -> bool:
        if p in valid_keys:
            return True
        return len(p) == 1
    unknown = [p for p in parts if not known(p)]
    if unknown:
        return False, f"Unbekannte Taste(n): {', '.join(unknown)}"
    try:
        if len(parts) == 1:
            pyautogui.press(parts[0])
        else:
            pyautogui.hotkey(*parts)
        return True, f"Tastenkombination '{combo}' wurde gesendet."
    except Exception as exc:
        return False, f"Tastendruck fehlgeschlagen: {exc}"


def click(x=None, y=None, button="left", clicks=1) -> Tuple[bool, str]:
    button = str(button or "left").lower()
    if button not in VALID_BUTTONS:
        button = "left"
    try:
        clicks = max(1, min(int(clicks), 3))
    except (TypeError, ValueError):
        clicks = 1
    try:
        coords = _clamp_coord(x, y) if x is not None and y is not None else None
        if coords:
            pyautogui.click(x=coords[0], y=coords[1], clicks=clicks, button=button)
            where = f"bei ({coords[0]}, {coords[1]})"
        else:
            pyautogui.click(clicks=clicks, button=button)
            where = "an der aktuellen Position"
        label = {"left": "Linksklick", "right": "Rechtsklick", "middle": "Mittelklick"}[button]
        plural = "" if clicks == 1 else f" x{clicks}"
        return True, f"{label}{plural} {where} wurde ausgefuehrt."
    except Exception as exc:
        return False, f"Mausklick fehlgeschlagen: {exc}"


def move_mouse(x, y) -> Tuple[bool, str]:
    coords = _clamp_coord(x, y)
    if coords is None:
        return False, "Ungueltige Koordinaten."
    try:
        pyautogui.moveTo(coords[0], coords[1], duration=0.15)
        return True, f"Maus wurde nach ({coords[0]}, {coords[1]}) bewegt."
    except Exception as exc:
        return False, f"Mausbewegung fehlgeschlagen: {exc}"


def scroll(amount) -> Tuple[bool, str]:
    try:
        amount = max(-1200, min(int(float(amount)), 1200))
    except (TypeError, ValueError):
        return False, "Ungueltiger Scroll-Betrag."
    try:
        pyautogui.scroll(amount)
        direction = "nach oben" if amount > 0 else "nach unten"
        return True, f"Es wurde {direction} gescrollt ({abs(amount)} Einheiten)."
    except Exception as exc:
        return False, f"Scrollen fehlgeschlagen: {exc}"
