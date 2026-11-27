"""UI-Automation ueber echte Windows-UI-Automation-Elemente.

Keine festen Bildschirmkoordinaten: Fenster und Controls werden ueber die
UI-Automation-API (uiautomation 2.x) gesucht, ueber ihre Eigenschaften
verglichen und - wenn eindeutig - ueber Invoke-/Value-Patterns bedient.

Alle oeffentlichen Funktionen liefern ``(ok, text)`` und behandeln fehlende
Fenster, mehrdeutige Treffer und nicht unterstuetzte Controls ausdruecklich.
"""
from __future__ import annotations

import threading
import time
from contextlib import contextmanager
from typing import Any, Dict, List, Optional, Tuple

from jarvis.utils.logger import log

_INTERACTIVE_TYPES = {
    "ButtonControl",
    "CheckBoxControl",
    "ComboBoxControl",
    "DataItemControl",
    "DocumentControl",
    "EditControl",
    "HyperlinkControl",
    "ListItemControl",
    "MenuControl",
    "MenuItemControl",
    "RadioButtonControl",
    "SliderControl",
    "SpinnerControl",
    "SplitButtonControl",
    "TabControl",
    "TabItemControl",
    "TreeItemControl",
}

_TEXT_TYPES = {"EditControl", "DocumentControl", "ComboBoxControl"}
_WINDOW_TYPES = {"WindowControl", "PaneControl"}
_ACTION_WAIT_SECONDS = 0.35
_UI_THREAD_STATE = threading.local()


class UIAutomationUnavailable(RuntimeError):
    """uiautomation ist nicht installiert oder COM nicht initialisierbar."""


@contextmanager
def _uia_context():
    """Initialisiert COM EINMAL pro Thread und liefert uiautomation.

    Wichtig: Der Initializer darf nicht nach jedem Tool-Aufruf wieder
    abgebaut werden. uiautomation haelt COM-/UIA-Objekte pro Thread; ein
    CoUninitialize zwischen zwei Aufrufen macht Folgeaufrufe im selben
    Worker-Thread unbrauchbar ("Falscher Parameter"). Der Initializer bleibt
    deshalb im Thread-Local bis zum Thread-Ende am Leben.
    """
    try:
        import uiautomation as auto
    except Exception as exc:  # noqa: BLE001
        raise UIAutomationUnavailable(
            f"UI-Automation nicht verfuegbar (uiautomation): {exc}"
        ) from exc
    initializer = getattr(auto, "UIAutomationInitializerInThread", None)
    if initializer is None:
        yield auto
        return
    holder = getattr(_UI_THREAD_STATE, "initializer", None)
    if holder is None:
        try:
            holder = initializer()
        except Exception as exc:  # noqa: BLE001
            raise UIAutomationUnavailable(
                f"UI-Automation konnte im Thread nicht initialisiert werden: {exc}"
            ) from exc
        _UI_THREAD_STATE.initializer = holder
    yield auto


def _safe_attr(ctrl, name: str, default=None):
    try:
        return getattr(ctrl, name)
    except Exception:
        return default


def _name(ctrl) -> str:
    return str(_safe_attr(ctrl, "Name", "") or "")


def _control_type(ctrl) -> str:
    return str(_safe_attr(ctrl, "ControlTypeName", "") or "")


def _is_enabled(ctrl) -> bool:
    return bool(_safe_attr(ctrl, "IsEnabled", True))


def _is_offscreen(ctrl) -> bool:
    return bool(_safe_attr(ctrl, "IsOffscreen", False))


def _rect(ctrl) -> Optional[Tuple[int, int, int, int]]:
    rect = _safe_attr(ctrl, "BoundingRectangle", None)
    if rect is None:
        return None
    try:
        return (int(rect.left), int(rect.top), int(rect.right), int(rect.bottom))
    except Exception:
        try:
            return tuple(int(v) for v in rect)  # type: ignore[return-value]
        except Exception:
            return None


def _value(ctrl) -> Optional[str]:
    try:
        pattern = ctrl.GetValuePattern()
        if pattern is None:
            return None
        result = getattr(pattern, "Value", None)
        return None if result is None else str(result)
    except Exception:
        return None


def _element_info(ctrl) -> Dict[str, Any]:
    ctype = _control_type(ctrl)
    return {
        "name": _name(ctrl),
        "type": ctype,
        "automation_id": str(_safe_attr(ctrl, "AutomationId", "") or ""),
        "class_name": str(_safe_attr(ctrl, "ClassName", "") or ""),
        "enabled": _is_enabled(ctrl),
        "offscreen": _is_offscreen(ctrl),
        "rect": _rect(ctrl),
        "value": _value(ctrl) if ctype in _TEXT_TYPES else None,
    }


def _format_element(index: int, info: Dict[str, Any]) -> str:
    parts = [f"{index}. {info['type'] or 'Control'} '{info['name'] or '(ohne Namen)'}'"]
    parts.append("aktiv" if info["enabled"] else "deaktiviert")
    if info.get("value") is not None:
        parts.append(f"Wert: {str(info['value'])[:120]!r}")
    if info.get("automation_id"):
        parts.append(f"AutomationId={info['automation_id']}")
    if info.get("class_name"):
        parts.append(f"Class={info['class_name']}")
    if info.get("rect"):
        left, top, right, bottom = info["rect"]
        parts.append(f"@({left},{top},{right-left}x{bottom-top})")
    return " | ".join(parts)


def _window_label(ctrl) -> str:
    title = _name(ctrl)
    ctype = _control_type(ctrl)
    return f"'{title}'" if title else f"({ctype or 'Fenster'} ohne Titel)"


def _find_window(auto, window_title: str = ""):
    """Liefert (window, fehler). Ohne Titel das aktive Vordergrundfenster."""
    title = str(window_title or "").strip()
    try:
        if not title:
            fg = auto.GetForegroundControl()
            if fg is None:
                return None, "Kein aktives Fenster erkennbar."
            top = fg.GetTopLevelControl()
            return (top or fg), ""
        root = auto.GetRootControl()
        exact: List[Any] = []
        partial: List[Any] = []
        wanted = title.casefold()
        for child in root.GetChildren():
            ctype = _control_type(child)
            if ctype not in _WINDOW_TYPES:
                continue
            if _is_offscreen(child):
                continue
            name = _name(child)
            if not name:
                continue
            folded = name.casefold()
            if folded == wanted:
                exact.append(child)
            elif wanted in folded:
                partial.append(child)
        if len(exact) > 1:
            listing = "\n".join(f"- {_window_label(w)}" for w in exact[:8])
            return None, (
                f"Mehrere Fenster haben exakt den Titel '{window_title}':\n{listing}\n"
                "Bitte das gemeinte Fenster genauer benennen."
            )
        if exact:
            return exact[0], ""
        if len(partial) == 1:
            return partial[0], ""
        if len(partial) > 1:
            listing = "\n".join(f"- {_window_label(w)}" for w in partial[:8])
            return None, (
                f"Mehrere Fenster passen zu '{window_title}':\n{listing}\n"
                "Bitte den Titel genauer angeben."
            )
        return None, f"Kein sichtbares Fenster mit '{window_title}' gefunden."
    except Exception as exc:  # noqa: BLE001
        return None, f"Fenster konnte nicht ermittelt werden: {exc}"


def _walk(root, max_depth: int = 4, max_items: int = 120):
    """Traversiert den Control-Baum begrenzt; liefert [(control, info), ...]."""
    found: List[Tuple[Any, Dict[str, Any]]] = []

    def visit(parent, depth: int) -> None:
        if len(found) >= max_items:
            return
        try:
            children = parent.GetChildren()
        except Exception:
            return
        for child in children or []:
            if len(found) >= max_items:
                return
            try:
                info = _element_info(child)
            except Exception:
                continue
            found.append((child, info))
            if depth < max_depth:
                visit(child, depth + 1)

    visit(root, 1)
    return found


def _normalize_type(value: str) -> str:
    text = str(value or "").strip().casefold().replace(" ", "").replace("_", "")
    if text and not text.endswith("control"):
        text += "control"
    return text


def _matches(info: Dict[str, Any], name: str, control_type: str = "",
             exact: bool = False, automation_id: str = "") -> bool:
    wanted = str(name or "").strip().casefold()
    wanted_id = str(automation_id or "").strip().casefold()
    if not wanted and not wanted_id:
        return False
    actual = str(info.get("name") or "").casefold()
    if wanted:
        if exact:
            if actual != wanted:
                return False
        elif wanted not in actual:
            return False
    if wanted_id:
        actual_id = str(info.get("automation_id") or "").casefold()
        if wanted_id not in actual_id:
            return False
    if control_type:
        if str(info.get("type") or "").casefold() != _normalize_type(control_type):
            return False
    return True


def _find_matches(root, name: str, control_type: str = "", exact: bool = False,
                  max_depth: int = 6, max_items: int = 250,
                  automation_id: str = ""):
    matches = []
    for ctrl, info in _walk(root, max_depth=max_depth, max_items=max_items):
        if _matches(info, name, control_type, exact, automation_id):
            matches.append((ctrl, info))
    return matches


def _ambiguous_message(name: str, matches) -> str:
    listing = "\n".join(
        _format_element(i, info) for i, (_ctrl, info) in enumerate(matches[:10])
    )
    return (
        f"Das Element '{name}' ist nicht eindeutig ({len(matches)} Treffer):\n"
        f"{listing}\nBitte mit index (0-basiert) oder genauerem Namen/Control-Typ waehlen."
    )


def list_ui_elements(window_title: str = "", max_depth: int = 4,
                      max_items: int = 80,
                      interactive_only: bool = True) -> Tuple[bool, str]:
    """Listet die Controls des aktiven/angegebenen Fensters auf."""
    try:
        max_depth = max(1, min(int(max_depth or 4), 6))
        max_items = max(1, min(int(max_items or 80), 200))
    except (TypeError, ValueError):
        max_depth, max_items = 4, 80
    try:
        with _uia_context() as auto:
            window, error = _find_window(auto, window_title)
            if window is None:
                return False, error
            found = _walk(window, max_depth=max_depth, max_items=max_items)
    except UIAutomationUnavailable as exc:
        return False, str(exc)
    except Exception as exc:  # noqa: BLE001
        log.exception("UI-Elemente konnten nicht gelesen werden")
        return False, f"UI-Elemente konnten nicht gelesen werden: {exc}"

    shown = []
    for ctrl, info in found:
        if interactive_only and info["type"] not in _INTERACTIVE_TYPES:
            continue
        if not info["name"] and not info["automation_id"]:
            continue
        shown.append((ctrl, info))
    if not shown:
        mode = "interaktive " if interactive_only else ""
        return True, f"Keine {mode}UI-Elemente in {_window_label(window)} gefunden."
    lines = [
        f"Fenster {_window_label(window)}: {len(shown)} passende UI-Elemente "
        f"(Baum begrenzt auf Tiefe {max_depth})."
    ]
    lines.extend(_format_element(i, info) for i, (_ctrl, info) in enumerate(shown))
    return True, "\n".join(lines)


def find_ui_element(name: str = "", window_title: str = "", control_type: str = "",
                    exact: bool = False, automation_id: str = "") -> Tuple[bool, str]:
    """Sucht Controls nach Name und/oder AutomationId; klickt nichts."""
    wanted = str(name or "").strip()
    wanted_id = str(automation_id or "").strip()
    if not wanted and not wanted_id:
        return False, "Kein Elementname und keine AutomationId angegeben."
    try:
        with _uia_context() as auto:
            window, error = _find_window(auto, window_title)
            if window is None:
                return False, error
            matches = _find_matches(window, wanted, control_type, exact,
                                    automation_id=wanted_id)
    except UIAutomationUnavailable as exc:
        return False, str(exc)
    except Exception as exc:  # noqa: BLE001
        log.exception("UI-Element-Suche fehlgeschlagen")
        return False, f"UI-Element-Suche fehlgeschlagen: {exc}"

    label = wanted or wanted_id
    if not matches:
        hint = " exakt" if exact else ""
        return True, (
            f"Kein UI-Element mit dem Namen '{label}'{hint} in "
            f"{_window_label(window)} gefunden. Es wurde nichts angeklickt."
        )
    lines = [
        f"{len(matches)} Treffer fuer '{label}' in {_window_label(window)}:"
    ]
    lines.extend(_format_element(i, info) for i, (_ctrl, info) in enumerate(matches[:20]))
    if len(matches) > 1:
        lines.append("Mehrdeutig: fuer eine Aktion index angeben, sonst wird nichts ausgefuehrt.")
    return True, "\n".join(lines)


def click_confirmation(args: dict) -> str:
    """Konkrete Bestaetigung auch fuer namenlose Controls (AutomationId)."""
    data = dict(args or {})
    label = str(data.get("name") or data.get("automation_id") or "(unbekannt)")
    return f"Das UI-Element '{label}' wirkt riskant. Wirklich klicken?"


def _resolve_action_target(window, name: str, control_type: str, exact: bool,
                           index: Optional[int], text_only: bool = False,
                           automation_id: str = ""):
    matches = _find_matches(window, name, control_type, exact,
                            automation_id=automation_id)
    if text_only:
        matches = [
            (ctrl, info) for ctrl, info in matches
            if info.get("type") in _TEXT_TYPES or info.get("value") is not None
        ]
    if not matches:
        kind = "Eingabefeld" if text_only else "UI-Element"
        return None, None, f"Kein passendes {kind} '{name}' in {_window_label(window)} gefunden."
    if len(matches) > 1:
        if index is None:
            return None, None, _ambiguous_message(name, matches)
        try:
            index = int(index)
        except (TypeError, ValueError):
            return None, None, "index muss eine Ganzzahl sein."
        if index < 0 or index >= len(matches):
            return None, None, (
                f"index {index} liegt ausserhalb von 0..{len(matches) - 1}."
            )
        matches = [matches[index]]
    elif index not in (None, 0):
        return None, None, f"Nur ein Treffer vorhanden; index {index} ist ungueltig."
    ctrl, info = matches[0]
    return ctrl, info, ""


def _activate(ctrl) -> str:
    """Bevorzugt echte UIA-Patterns; Klick nur als letzter Element-Fallback."""
    for getter, method, label in (
        ("GetInvokePattern", "Invoke", "InvokePattern"),
        ("GetTogglePattern", "Toggle", "TogglePattern"),
        ("GetSelectionItemPattern", "Select", "SelectionItemPattern"),
    ):
        fn = getattr(ctrl, getter, None)
        if fn is None:
            continue
        try:
            pattern = fn()
        except Exception:
            pattern = None
        if pattern is not None and hasattr(pattern, method):
            getattr(pattern, method)()
            return label
    click = getattr(ctrl, "Click", None)
    if click is None:
        raise RuntimeError("Control unterstuetzt kein Invoke/Toggle/Selection und keinen Element-Klick.")
    click()
    return "UI-Element-Klick"


def _verification(auto, window, ctrl) -> str:
    parts = []
    try:
        fg = auto.GetForegroundControl()
        top = fg.GetTopLevelControl() if fg is not None and hasattr(fg, "GetTopLevelControl") else fg
        if top is not None:
            parts.append(f"Vordergrund: {_window_label(top)}")
    except Exception:
        pass
    try:
        parts.append(f"Fenster: {_window_label(window)}")
    except Exception:
        parts.append("Fenster nicht mehr abfragbar")
    try:
        state = "aktiv" if _is_enabled(ctrl) else "deaktiviert"
        value = _value(ctrl)
        suffix = f", Wert={value!r}" if value is not None else ""
        parts.append(f"Element: {state}{suffix}")
    except Exception:
        parts.append("Element nach Aktion nicht mehr abfragbar (Zustand geaendert)")
    return "; ".join(parts)


def click_ui_element(name: str = "", window_title: str = "", control_type: str = "",
                     index: Optional[int] = None,
                     exact: bool = False,
                     automation_id: str = "") -> Tuple[bool, str]:
    """Klickt ein eindeutiges UI-Element ueber sein echtes UIA-Control."""
    wanted = str(name or "").strip()
    wanted_id = str(automation_id or "").strip()
    if not wanted and not wanted_id:
        return False, "Kein Elementname und keine AutomationId angegeben."
    label = wanted or wanted_id
    try:
        with _uia_context() as auto:
            window, error = _find_window(auto, window_title)
            if window is None:
                return False, error
            ctrl, info, error = _resolve_action_target(
                window, wanted, control_type, exact, index,
                automation_id=wanted_id,
            )
            if ctrl is None:
                return False, error
            if not _is_enabled(ctrl):
                return False, (
                    f"Das Element '{label}' ist deaktiviert - es wurde nichts geklickt."
                )
            if info.get("offscreen"):
                return False, (
                    f"Das Element '{label}' ist nicht sichtbar - es wurde nichts geklickt."
                )
            try:
                method = _activate(ctrl)
            except Exception as exc:  # noqa: BLE001
                return False, f"Element '{label}' konnte nicht ausgeloest werden: {exc}"
            time.sleep(_ACTION_WAIT_SECONDS)
            verification = _verification(auto, window, ctrl)
    except UIAutomationUnavailable as exc:
        return False, str(exc)
    except Exception as exc:  # noqa: BLE001
        log.exception("UI-Klick fehlgeschlagen")
        return False, f"UI-Klick fehlgeschlagen: {exc}"
    return True, (
        f"UI-Element '{label}' ueber {method} ausgeloest. "
        f"Verifikation: {verification}. Falls keine Aenderung sichtbar ist, "
        "bitte mit get_ui_state/list_ui_elements pruefen."
    )


def set_ui_text(name: str = "", text: str = "", window_title: str = "",
                control_type: str = "", index: Optional[int] = None,
                exact: bool = False, append: bool = False,
                automation_id: str = "") -> Tuple[bool, str]:
    """Schreibt Text in ein eindeutiges Eingabefeld (ValuePattern bevorzugt)."""
    wanted = str(name or "").strip()
    wanted_id = str(automation_id or "").strip()
    value = str(text if text is not None else "")
    if not wanted and not wanted_id:
        return False, "Kein Elementname und keine AutomationId angegeben."
    label = wanted or wanted_id
    if value == "":
        return False, "Kein Text angegeben."
    try:
        with _uia_context() as auto:
            window, error = _find_window(auto, window_title)
            if window is None:
                return False, error
            ctrl, info, error = _resolve_action_target(
                window, wanted, control_type, exact, index, text_only=True,
                automation_id=wanted_id,
            )
            if ctrl is None:
                return False, error
            if not _is_enabled(ctrl):
                return False, (
                    f"Das Eingabefeld '{label}' ist deaktiviert - es wurde nichts geschrieben."
                )
            pattern = None
            try:
                pattern = ctrl.GetValuePattern()
            except Exception:
                pattern = None
            target = value
            if append:
                current = _value(ctrl)
                if current is None:
                    return False, (
                        f"'{label}' unterstuetzt kein ValuePattern; Anhaengen ist nicht sicher moeglich."
                    )
                target = current + value
            if pattern is not None and hasattr(pattern, "SetValue"):
                try:
                    pattern.SetValue(target)
                except Exception as exc:  # noqa: BLE001
                    return False, f"Text konnte nicht gesetzt werden: {exc}"
                time.sleep(0.15)
                actual = _value(ctrl)
                if actual == target:
                    return True, (
                        f"Text in '{wanted}' gesetzt und verifiziert "
                        f"({len(target)} Zeichen)."
                    )
                return False, (
                    f"Text gesetzt, aber Verifikation weicht ab: erwartet "
                    f"{target!r}, gelesen {actual!r}."
                )
            if info.get("type") not in _TEXT_TYPES:
                return False, (
                    f"'{label}' ist kein geeignetes Eingabefeld ({info.get('type')}). "
                    "Es wurde nichts geschrieben."
                )
            if append:
                return False, "Anhaengen ohne ValuePattern ist nicht moeglich."
            try:
                ctrl.SetFocus()
                ctrl.SendKeys(value, interval=0.01)
            except Exception as exc:  # noqa: BLE001
                return False, f"Text konnte nicht eingegeben werden: {exc}"
            time.sleep(0.2)
            actual = _value(ctrl)
            if actual is not None and actual == value:
                return True, f"Text in '{wanted}' eingegeben und verifiziert."
            return True, (
                f"Text in '{wanted}' eingegeben; der Inhalt ist bei diesem Control "
                "nicht per ValuePattern verifizierbar. Bitte mit get_ui_state pruefen."
            )
    except UIAutomationUnavailable as exc:
        return False, str(exc)
    except Exception as exc:  # noqa: BLE001
        log.exception("UI-Texteingabe fehlgeschlagen")
        return False, f"UI-Texteingabe fehlgeschlagen: {exc}"


def get_ui_state(window_title: str = "", name: str = "", control_type: str = "",
                 exact: bool = False, automation_id: str = "") -> Tuple[bool, str]:
    """Liest Fenster-/Elementzustand - insbesondere zur Verifikation."""
    try:
        with _uia_context() as auto:
            window, error = _find_window(auto, window_title)
            if window is None:
                return False, error
            title = _name(window)
            fg = auto.GetForegroundControl()
            fg_top = fg.GetTopLevelControl() if fg is not None and hasattr(fg, "GetTopLevelControl") else fg
            foreground = _window_label(fg_top) if fg_top is not None else "unbekannt"
            base = (
                f"Fenster {_window_label(window)} (Class={_safe_attr(window, 'ClassName', '') or '-'}); "
                f"Vordergrund={foreground}."
            )
            wanted = str(name or "").strip()
            wanted_id = str(automation_id or "").strip()
            if not wanted and not wanted_id:
                return True, base
            matches = _find_matches(window, wanted, control_type, exact,
                                    automation_id=wanted_id)
            label = wanted or wanted_id
    except UIAutomationUnavailable as exc:
        return False, str(exc)
    except Exception as exc:  # noqa: BLE001
        log.exception("UI-Zustand nicht lesbar")
        return False, f"UI-Zustand nicht lesbar: {exc}"

    if not matches:
        return True, base + f" Kein Element '{label}' gefunden."
    lines = [base + f" {len(matches)} Treffer fuer '{label}':"]
    lines.extend(_format_element(i, info) for i, (_ctrl, info) in enumerate(matches[:10]))
    return True, "\n".join(lines)
