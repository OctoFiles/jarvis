"""Vollzugriff auf Maus und Tastatur: ein Werkzeug fuer alle Eingaben.

Buendelt Bewegen, Klicken, Ziehen, Scrollen, Tasten, Tastenkombinationen,
Tastenhalten und Tippen. Unter Wayland laeuft alles ueber ydotool
(input_control), damit auch native Wayland-Fenster und alle Monitore
erreicht werden. Das Modell braucht nur dieses eine Werkzeug und darf
niemals sagen, Maus oder Tastatur seien nicht steuerbar.
"""
from __future__ import annotations

import ast
import json
import math
from typing import Tuple

from jarvis.tools import input_control


def _keys_string(keys) -> str:
    """Macht aus Liste oder Text eine Tastenkombination wie 'ctrl+c'."""
    if keys is None:
        return ""
    if isinstance(keys, (list, tuple)):
        parts = [str(k).strip() for k in keys if str(k).strip()]
        return "+".join(parts)
    raw = str(keys).strip()
    if raw.startswith("["):
        parsed = None
        try:
            parsed = json.loads(raw)
        except ValueError:
            try:
                parsed = ast.literal_eval(raw)
            except (ValueError, SyntaxError):
                parsed = None
        if isinstance(parsed, (list, tuple)):
            parts = [str(k).strip() for k in parsed if str(k).strip()]
            out = "+".join(parts)
            # Falls eine Liste als einzelnes Element verpackt war: rekursiv.
            if out.startswith("["):
                return _keys_string(out)
            return out
    return raw


def _number(value, name: str):
    if value is None or str(value).strip() == "":
        return None
    try:
        num = float(str(value).replace(",", "."))
    except (TypeError, ValueError):
        raise ValueError(f"Argument '{name}' muss eine Zahl sein.")
    if not math.isfinite(num):
        raise ValueError(f"Argument '{name}' muss eine endliche Zahl sein.")
    return num


def pc_control(action: str = "", x=None, y=None, x2=None, y2=None,
               dx=None, dy=None, button: str = "left", clicks=None,
               amount=None, horizontal=None, keys="", text: str = "",
               duration: float = 0.3) -> Tuple[bool, str]:
    """Steuert Maus und Tastatur vollstaendig (eine Aktion pro Aufruf)."""
    act = str(action or "").strip().lower().replace("-", "_").replace(" ", "_")
    if not act:
        if text:
            act = "type_text"
        elif keys:
            act = "press_key"
        elif x2 is not None or y2 is not None:
            act = "drag"
        elif dx is not None or dy is not None:
            act = "move_mouse"
        elif x is not None or y is not None:
            act = "move_mouse"
        else:
            act = "cursor_position"

    try:
        x = _number(x, "x")
        y = _number(y, "y")
        x2 = _number(x2, "x2")
        y2 = _number(y2, "y2")
        dx = _number(dx, "dx")
        dy = _number(dy, "dy")
        amount = _number(amount, "amount")
        horizontal = _number(horizontal, "horizontal")
    except ValueError as exc:
        return False, str(exc)
    try:
        dur_val = _number(duration, "duration")
    except ValueError as exc:
        return False, str(exc)
    duration = 0.3 if dur_val is None else max(0.0, min(dur_val, 10.0))
    try:
        click_count = 1 if clicks is None or str(clicks).strip() == "" else int(float(clicks))
    except (TypeError, ValueError):
        return False, "Argument 'clicks' muss eine ganze Zahl sein."
    if click_count < 1 or click_count > 10:
        return False, "Argument 'clicks' muss zwischen 1 und 10 liegen."

    def _partial_xy_error() -> Tuple[bool, str]:
        return False, ("Bitte x UND y angeben (oder beide weglassen, um an der "
                       "aktuellen Mausposition zu klicken).")

    # ---- Maus bewegen -------------------------------------------------
    if act in ("move_mouse", "move", "mouse_move", "maus_bewegen",
               "move_cursor", "bewege_maus"):
        if dx is not None or dy is not None:
            ddx = int(round(dx if dx is not None else 0))
            ddy = int(round(dy if dy is not None else 0))
            return input_control.move_mouse_relative(ddx, ddy)
        if x is None and y is None:
            # "Bewege die Maus ein kleines Stueck" ohne Richtung.
            return input_control.move_mouse_relative(80, 0)
        if x is None or y is None:
            return False, "Fuer move_mouse bitte x und y (oder dx und dy) angeben."
        return input_control.move_mouse(x, y)

    if act in ("move_mouse_relative", "move_relative", "relative_move"):
        if dx is None and dy is None:
            return input_control.move_mouse_relative(80, 0)
        return input_control.move_mouse_relative(dx if dx is not None else 0,
                                                 dy if dy is not None else 0)

    # ---- Klicken ------------------------------------------------------
    if act in ("click", "mouse_click", "left_click", "click_mouse",
               "klick", "linksklick"):
        if (x is None) != (y is None):
            return _partial_xy_error()
        if x is None:
            return input_control.click(None, None, button=button,
                                       clicks=click_count)
        return input_control.click(x, y, button=button, clicks=click_count)

    if act in ("double_click", "doppelklick", "doubleclick"):
        if (x is None) != (y is None):
            return _partial_xy_error()
        if x is None:
            return input_control.click(None, None, button=button, clicks=2)
        return input_control.click(x, y, button=button, clicks=2)

    if act in ("right_click", "rechtsklick", "context_click"):
        if (x is None) != (y is None):
            return _partial_xy_error()
        if x is None:
            return input_control.click(None, None, button="right", clicks=1)
        return input_control.click(x, y, button="right", clicks=1)

    if act in ("middle_click", "mittelklick"):
        if (x is None) != (y is None):
            return _partial_xy_error()
        if x is None:
            return input_control.click(None, None, button="middle", clicks=1)
        return input_control.click(x, y, button="middle", clicks=1)

    # ---- Maus halten / loslassen / ziehen -----------------------------
    if act in ("mouse_down", "mousedown", "button_down", "maustaste_halten"):
        return input_control.mouse_down(button)

    if act in ("mouse_up", "mouseup", "button_up", "maustaste_loslassen"):
        return input_control.mouse_up(button)

    if act in ("drag", "mouse_drag", "drag_mouse", "ziehen", "drag_and_drop"):
        if (x is None) != (y is None):
            return _partial_xy_error()
        if x is None:
            pos = input_control.get_cursor_position()
            if pos is None:
                return False, "Aktuelle Mausposition unbekannt; bitte x und y angeben."
            x, y = float(pos[0]), float(pos[1])
        if x2 is None or y2 is None:
            if dx is not None or dy is not None:
                x2 = x + (dx if dx is not None else 0)
                y2 = y + (dy if dy is not None else 0)
            else:
                return False, ("Fuer drag bitte x2 und y2 (Ziel) oder dx und dy "
                               "(relative Strecke) angeben.")
        if x2 is None or y2 is None:
            return False, "Fuer drag bitte x2 UND y2 (oder dx und dy) angeben."
        return input_control.drag(x, y, x2, y2, button=button, duration=duration)

    # ---- Scrollen -----------------------------------------------------
    if act in ("scroll", "mouse_scroll", "wheel", "scrollen"):
        if amount is None and horizontal is None:
            vertical, horiz = -300, 0
        else:
            vertical = amount if amount is not None else 0
            horiz = horizontal if horizontal is not None else 0
        return input_control.scroll(int(round(vertical)), int(round(horiz)))

    # ---- Tastatur -----------------------------------------------------
    if act in ("press_key", "key", "key_press", "keyboard_press", "press",
               "hotkey", "combo", "taste", "tastenkombination"):
        combo = _keys_string(keys)
        if not combo:
            return False, "Keine Taste angegeben (z.B. keys='ctrl+c' oder 'super')."
        return input_control.press_key(combo)

    if act in ("key_down", "hold_key", "keyboard_key_down", "taste_halten"):
        combo = _keys_string(keys)
        if not combo:
            return False, "Keine Taste angegeben."
        return input_control.key_down(combo)

    if act in ("key_up", "release_key", "keyboard_key_up", "taste_loslassen"):
        combo = _keys_string(keys)
        if not combo:
            return False, "Keine Taste angegeben."
        return input_control.key_up(combo)

    if act in ("type_text", "type", "write", "keyboard_type", "tippe",
               "text_eingeben", "eingeben"):
        if not str(text or "").strip():
            return False, "Kein Text angegeben."
        return input_control.type_text(str(text))

    if act in ("cursor_position", "position", "get_cursor_position",
               "mausposition"):
        pos = input_control.get_cursor_position()
        if pos is None:
            return False, "Mausposition konnte nicht gelesen werden."
        return True, f"Mauszeiger ist bei ({pos[0]}, {pos[1]})."

    return False, (
        f"Unbekannte Aktion '{action}'. Erlaubt: move_mouse, click, "
        "double_click, right_click, middle_click, mouse_down, mouse_up, drag, "
        "scroll, press_key, key_down, key_up, type_text, cursor_position.")
