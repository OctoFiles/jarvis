"""Schritt 9: Ergebnis pruefen (verify) und auf Zustand warten (wait_for).

Baut auf den vorhandenen Bausteinen auf:
- ``screen_tools.verify_screen_state`` und die Fenstertitel-Kandidaten aus
  dem open_app-Verify-Hook der Registry,
- ``platform_compat._window_exists`` / ``list_windows`` /
  ``window_list_available`` fuer die Fensterpruefung,
- ``file_tools.resolve_path`` fuer die Dateipruefung (Safety-Gate bleibt),
- ``app_control_extra.get_system_volume`` fuer die Lautstaerkepruefung,
- ``ui_automation.find_ui_element`` fuer UI-Elemente.

Die Funktionen liefern den Tool-Vertrag ``(ok, text)`` und fuehren keine
veraendernden Aktionen aus. Zustandsnamen entsprechen dem Verify-Hook:
``ok``, ``fehler``, ``nicht_erkennbar``, ``nicht_verifizierbar``.
"""
from __future__ import annotations

import re
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from jarvis.tools import app_control, app_control_extra, file_tools, screen_tools, ui_automation
from jarvis.utils import platform_compat

WAIT_DEFAULT_TIMEOUT = 10.0
WAIT_MAX_TIMEOUT = 60.0
WAIT_POLL_INTERVAL = 0.25


def window_title_candidates(name: str) -> List[str]:
    """Kandidaten fuer die Fenstertitel-Pruefung (aus dem open_app-Hook).

    Das Modell nennt oft "Brave Browser" oder "brave-browser", waehrend im
    Fenstertitel nur "... - Brave" steht. Deshalb kanonischen Namen,
    Bereinigungen und Kurzformen pruefen - aber nur zur Bestaetigung.
    """
    base = str(name or "").strip()
    if not base:
        return ["app"]
    candidates: List[str] = []

    def add(value: str) -> None:
        text = str(value or "").strip()
        if text and text.lower() not in {c.lower() for c in candidates}:
            candidates.append(text)

    try:
        canon = app_control.canonicalize_query(base)
    except Exception:
        canon = base
    add(base)
    add(canon)
    try:
        for variant in app_control._alias_variants(canon):
            add(variant)
    except Exception:
        pass
    for value in (base, canon):
        stripped = re.sub(
            r"(?i)(?:[\s_-]+(?:browser|app|anwendung|programm|launcher|"
            r"desktop))+$", "", value,
        ).strip()
        add(stripped)
        first = re.split(r"[\s_-]+", value.strip())[0]
        if len(first) >= 3:
            add(first)
    return candidates[:10]


def _window_exists_probe(candidate: str) -> Optional[bool]:
    """Fragt die vorhandene Fensterpruefung (True/False/None)."""
    try:
        return platform_compat._window_exists(candidate)
    except Exception:
        return None


def _visible_window_titles() -> List[str]:
    try:
        return [str(title).strip() for title in platform_compat.list_windows()
                if str(title).strip()]
    except Exception:
        return []


def _active_window_matches(candidates: List[str]) -> Tuple[bool, str]:
    """Prueft den aktiven Fenstertitel ueber screen_tools (Verify-Hook-Logik)."""
    last_state = "nicht_erkennbar"
    for candidate in candidates:
        try:
            ok, state = screen_tools.verify_screen_state(
                candidate, check_window_title=True)
        except Exception:
            ok, state = False, "fehler"
        if ok:
            return True, "ok"
        last_state = state or last_state
    return False, last_state


def verify_window_state(name: str, *, active: bool = False) -> Tuple[bool, str]:
    """Prueft, ob ein Fenster offen (oder aktiv) ist.

    Rueckgabe: (bestaetigt, zustand) wie beim Verify-Hook.
    """
    raw = str(name or "").strip()
    if not raw:
        return False, "nicht_verifizierbar"
    candidates = window_title_candidates(raw)
    if active:
        return _active_window_matches(candidates)
    saw_false = False
    for candidate in candidates:
        exists = _window_exists_probe(candidate)
        if exists is True:
            return True, "ok"
        if exists is False:
            saw_false = True
    if saw_false:
        return False, "nicht_erkennbar"
    titles = _visible_window_titles()
    if titles:
        lowered = [title.lower() for title in titles]
        for candidate in candidates:
            needle = candidate.lower()
            if any(needle in title for title in lowered):
                return True, "ok"
        return False, "nicht_erkennbar"
    if not platform_compat.window_list_available():
        return False, "nicht_verifizierbar"
    active_ok, active_state = _active_window_matches(candidates)
    if active_ok:
        return True, "ok"
    if active_state in ("fehler", "nicht_verifizierbar"):
        return False, active_state
    return False, "nicht_erkennbar"


def verify_open_app_state(result_text: str, args: Dict[str, Any]) -> Tuple[bool, str]:
    """Verify-Hook fuer open_app: App muss im Vordergrund sein."""
    del result_text
    name = str((args or {}).get("name") or "app")
    return verify_window_state(name, active=True)


def _check_window_result(name: str, active: bool) -> Tuple[bool, str]:
    label = str(name or "").strip()
    if not label:
        return False, "Parameter 'name' fehlt fuer kind='window'."
    ok, state = verify_window_state(label, active=active)
    if ok:
        if active:
            return True, f"Bestaetigt: Fenster '{label}' ist aktiv im Vordergrund (Zustand: ok)."
        return True, f"Bestaetigt: Fenster '{label}' ist offen (Zustand: ok)."
    if state == "nicht_verifizierbar":
        return False, (f"Nicht bestaetigt: Fensterpruefung fuer '{label}' nicht "
                       "verfuegbar (Zustand: nicht_verifizierbar).")
    if state == "fehler":
        return False, (f"Nicht bestaetigt: Fensterpruefung fuer '{label}' "
                       "fehlgeschlagen (Zustand: fehler).")
    if active:
        return False, (f"Nicht bestaetigt: Fenster '{label}' ist nicht aktiv im "
                       "Vordergrund (Zustand: nicht_erkennbar).")
    return False, (f"Nicht bestaetigt: kein Fenster mit '{label}' gefunden "
                   "(Zustand: nicht_erkennbar).")


def _resolve_verify_path(raw_path: str) -> Path:
    """Loest einen Pfad fuer die Existenzpruefung ueber das gemeinsame Safety-Gate."""
    return file_tools.resolve_existing_path(raw_path)


def check_file_result(path: str) -> Tuple[bool, str]:
    raw = str(path or "").strip()
    if not raw:
        return False, "Parameter 'path' fehlt fuer kind='file'."
    try:
        resolved = _resolve_verify_path(raw)
    except Exception as exc:
        return False, f"Nicht bestaetigt: {exc}"
    try:
        exists = resolved.exists()
    except OSError as exc:
        return False, f"Nicht bestaetigt: Zugriff auf '{raw}' fehlgeschlagen: {exc}"
    if exists:
        kind = "Ordner" if resolved.is_dir() else "Datei"
        return True, f"Bestaetigt: {kind} vorhanden: {resolved} (Zustand: ok)."
    return False, (f"Nicht bestaetigt: Datei/Ordner nicht gefunden: {raw} "
                   "(Zustand: nicht_erkennbar).")


def _to_number(value: Any) -> Optional[float]:
    try:
        text = str(value).strip().replace(",", ".").replace("%", "").strip()
        if not text:
            return None
        return float(text)
    except (TypeError, ValueError):
        return None


def _parse_volume_level(text: str) -> Optional[int]:
    match = re.search(r"(\d{1,3})\s*%", str(text or ""))
    if not match:
        return None
    try:
        return max(0, min(100, int(match.group(1))))
    except ValueError:
        return None


def check_volume_result(expected: Any, tolerance: Any = 2) -> Tuple[bool, str]:
    if expected is None or str(expected).strip() == "":
        return False, "Parameter 'expected' fehlt fuer kind='volume'."
    exp = _to_number(expected)
    if exp is None or exp < 0 or exp > 100:
        return False, "Argument 'expected' muss zwischen 0 und 100 liegen."
    tol = _to_number(tolerance)
    if tol is None:
        tol = 2.0
    tol = max(0.0, tol)
    try:
        ok, message = app_control_extra.get_system_volume()
    except Exception as exc:
        return False, (f"Nicht bestaetigt: Systemlautstaerke nicht lesbar: {exc} "
                       "(Zustand: nicht_verifizierbar).")
    if not ok:
        return False, (f"Nicht bestaetigt: Systemlautstaerke nicht lesbar: {message} "
                       "(Zustand: nicht_verifizierbar).")
    level = _parse_volume_level(message)
    if level is None:
        return False, (f"Nicht bestaetigt: Lautstaerke nicht erkennbar aus '{message}' "
                       "(Zustand: nicht_verifizierbar).")
    is_muted = "stumm" in str(message).lower()
    muted = " [stumm]" if is_muted else ""
    if is_muted and exp > 0:
        return False, (f"Nicht bestaetigt: System ist stumm geschaltet "
                       f"(Lautstaerke {level}%{muted}, erwartet {exp:g}%).")
    if abs(level - exp) <= tol + 1e-9:
        return True, (f"Bestaetigt: Systemlautstaerke ist {level}% "
                      f"(erwartet {exp:g}% +/-{tol:g}%{muted}, Zustand: ok).")
    return False, (f"Nicht bestaetigt: Systemlautstaerke ist {level}%, "
                   f"erwartet {exp:g}% +/-{tol:g}%{muted}.")


def _normalize_kind(value: Any) -> str:
    text = str(value or "").strip().lower()
    text = re.sub(r"[\s\-]+", "_", text)
    mapping = {
        "window": "window", "fenster": "window", "window_open": "window",
        "fenster_offen": "window",
        "file": "file", "datei": "file", "ordner": "file", "folder": "file",
        "path": "file",
        "volume": "volume", "lautstaerke": "volume", "lautstärke": "volume",
        "system_volume": "volume", "systemlautstaerke": "volume", "ton": "volume",
        "ui_element": "ui_element", "ui": "ui_element", "element": "ui_element",
        "button": "ui_element", "control": "ui_element", "ui_element_visible": "ui_element",
    }
    return mapping.get(text, text)


def _to_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if str(value or "").strip().lower() in ("1", "true", "ja", "yes", "an", "on", "aktiv"):
        return True
    return False


def verify(kind: Any = "", name: str = "", path: str = "", active: Any = False,
           expected: Any = None, tolerance: Any = 2) -> Tuple[bool, str]:
    """Prueft das Ergebnis einer Aktion (Fenster, Datei oder Lautstaerke)."""
    norm = _normalize_kind(kind)
    if not norm:
        return False, "Parameter 'kind' fehlt (erlaubt: window, file, volume)."
    if norm == "window":
        return _check_window_result(name, _to_bool(active))
    if norm == "file":
        return check_file_result(path)
    if norm == "volume":
        return check_volume_result(expected, tolerance)
    return False, (f"Unbekannter kind '{kind}'. Erlaubt: window, file, volume.")


def _ui_element_not_found(text: str) -> bool:
    low = str(text or "").strip().lower()
    return low.startswith("kein ui-element") or "kein ui-element mit dem namen" in low


def _ui_unavailable_message(text: str) -> bool:
    low = str(text or "").lower()
    return any(token in low for token in (
        "nicht verfuegbar", "nicht verfügbar", "nicht installiert",
        "nur unter windows", "ui-automation", "uiautomation", "pywinauto",
        "comtypes", "windows-only", "windows only",
    ))


def _ui_permanent_error(text: str) -> bool:
    low = str(text or "").lower()
    return any(token in low for token in (
        "fehlgeschlagen", "kein elementname", "keine automationid",
        "ungueltig", "ungültig", "mehrdeutig",
    ))


def wait_for(kind: Any = "", name: str = "", timeout: Any = WAIT_DEFAULT_TIMEOUT,
             window_title: str = "") -> Tuple[bool, str]:
    """Wartet mit Timeout auf ein Fenster oder ein UI-Element."""
    norm = _normalize_kind(kind)
    if not norm:
        return False, "Parameter 'kind' fehlt (erlaubt: window, ui_element)."
    if norm not in ("window", "ui_element"):
        return False, (f"Unbekannter kind '{kind}' fuer wait_for. "
                       "Erlaubt: window, ui_element.")
    label = str(name or "").strip()
    if not label:
        return False, "Parameter 'name' fehlt."
    if timeout is None or str(timeout).strip() == "":
        timeout_value = WAIT_DEFAULT_TIMEOUT
    else:
        parsed = _to_number(timeout)
        if parsed is None:
            return False, "Argument 'timeout' muss eine Zahl in Sekunden sein."
        timeout_value = max(0.0, min(WAIT_MAX_TIMEOUT, parsed))
    started = time.monotonic()
    deadline = started + timeout_value
    attempts = 0
    last_state = "nicht_erkennbar"
    while True:
        attempts += 1
        if norm == "window":
            ok, state = verify_window_state(label, active=False)
            if ok:
                elapsed = time.monotonic() - started
                return True, (f"Bestaetigt: Fenster '{label}' nach {elapsed:.1f}s "
                              f"gefunden ({attempts} Versuche, Zustand: ok).")
            last_state = state or "nicht_erkennbar"
            if last_state == "nicht_verifizierbar":
                elapsed = time.monotonic() - started
                return False, (f"Fensterpruefung nicht verfuegbar: '{label}' kann "
                               f"nicht geprueft werden (Zustand: nicht_verifizierbar, "
                               f"{elapsed:.1f}s).")
        else:
            try:
                found, text = ui_automation.find_ui_element(
                    name=label, window_title=window_title)
            except Exception as exc:
                found, text = False, f"UI-Element-Suche fehlgeschlagen: {exc}"
            if found and not _ui_element_not_found(text):
                elapsed = time.monotonic() - started
                first_line = str(text or "").splitlines()[0][:160] if text else ""
                return True, (f"Bestaetigt: UI-Element '{label}' nach {elapsed:.1f}s "
                              f"gefunden ({attempts} Versuche). {first_line}").strip()
            if not found and _ui_unavailable_message(text):
                return False, (f"UI-Element-Suche nicht verfuegbar: {text} "
                               "(Zustand: nicht_verifizierbar).")
            if not found and _ui_permanent_error(text):
                return False, (f"UI-Element-Suche fehlgeschlagen: {text}"
                               if "fehlgeschlagen" in str(text or "").lower()
                               else f"UI-Element-Suche nicht moeglich: {text}")
            last_state = "nicht_erkennbar" if found else "fehler"
        now = time.monotonic()
        if now >= deadline:
            break
        time.sleep(min(WAIT_POLL_INTERVAL, max(0.0, deadline - now)))
    elapsed = time.monotonic() - started
    if norm == "window":
        return False, (f"Timeout nach {elapsed:.1f}s: Fenster '{label}' nicht "
                       f"gefunden (Versuche: {attempts}, Zustand: {last_state}).")
    return False, (f"Timeout nach {elapsed:.1f}s: UI-Element '{label}' nicht "
                   f"gefunden (Versuche: {attempts}, Zustand: {last_state}).")
