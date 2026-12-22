"""Tool, mit dem Jarvis seine eigenen Einstellungen selbst aendern kann.

Nur eine kuratierte, sichere Liste von Benutzer-Einstellungen ist ueber
das Tool aenderbar (kein Server-Host, keine Pfade, keine kritischen Flags).
Aenderungen werden sofort gespeichert und - wo moeglich - live angewandt.
"""
from __future__ import annotations

from typing import Any, Callable, Dict, Optional, Tuple

from jarvis.utils.logger import log

# Schluessel -> (Typ, Minimum, Maximum, erlaubte Werte oder None)
_SETTING_SPECS: Dict[str, Tuple[str, float, float, Any]] = {
    "tts_enabled": ("bool", 0.0, 1.0, None),
    "tts_volume": ("float", 0.0, 1.0, None),
    "tts_rate": ("int", 60.0, 400.0, None),
    "tts_pitch": ("int", -6.0, 6.0, None),
    "tts_warmth": ("int", 0.0, 100.0, None),
    "tts_voice_id": ("str", 0.0, 0.0, None),
    "tts_engine": ("str", 0.0, 0.0, ("piper", "edge", "kokoro", "sapi")),
    "piper_voice": ("str", 0.0, 0.0, None),
    "tts_edge_voice": ("str", 0.0, 0.0, None),
    "kokoro_voice": ("str", 0.0, 0.0, None),
    "wake_word": ("str", 0.0, 0.0, None),
    "wake_threshold": ("float", 0.05, 0.95, None),
    "require_confirmation": ("bool", 0.0, 1.0, None),
    "history_limit": ("int", 2.0, 30.0, None),
    "max_tokens": ("int", 50.0, 2000.0, None),
    "stt_language": ("str", 0.0, 0.0, None),
    "language": ("str", 0.0, 0.0, None),
    "auto_listen_on_start": ("bool", 0.0, 1.0, None),
    "autostart": ("bool", 0.0, 1.0, None),
    # Rechte-Stufen fuer Handy/Web, Telegram und Satellit (1 = lesen,
    # 2 = aendern, 3 = alles). Damit kann Jarvis die Freigaben selbst setzen.
    "remote_web_max_tier": ("int", 1.0, 3.0, None),
    "remote_telegram_max_tier": ("int", 1.0, 3.0, None),
    "remote_satellite_max_tier": ("int", 1.0, 3.0, None),
}

# Live-Anwender-Hooks: Schluessel -> Callable(value). Wird von der GUI
# registriert, damit Aenderungen sofort am laufenden System wirken.
_LIVE_HOOKS: Dict[str, Callable[[Any], None]] = {}


def register_live_hook(key: str, func: Optional[Callable[[Any], None]]) -> None:
    """Registriert (oder mit ``func=None`` entfernt) einen Live-Hook.

    ``_LIVE_HOOKS`` ist modul-global. Ohne Deregistrierung zeigen die Hooks
    nach einem Fenster-Neuaufbau auf ein zerstoertes QMainWindow - die
    Aufrufer fangen den RuntimeError zwar ab, aber das Log zu fuellen ist
    sinnlos.
    """
    if func is None:
        _LIVE_HOOKS.pop(key, None)
    else:
        _LIVE_HOOKS[key] = func


def unregister_live_hooks(keys) -> None:
    """Entfernt mehrere Hooks auf einmal (z.B. beim Schliessen des Fensters)."""
    for key in keys:
        _LIVE_HOOKS.pop(key, None)


def _coerce(kind: str, raw: Any) -> Any:
    raw = str(raw).strip()
    if kind == "bool":
        low = raw.lower()
        if low in ("true", "1", "yes", "ja", "an", "on", "ein"):
            return True
        if low in ("false", "0", "no", "nein", "aus", "off", "ausgeschaltet"):
            return False
        # Kein stilles 'False' bei Tippfehlern wie '0.8' oder 'vielleicht'.
        raise ValueError(f"kein Wahrheitswert: {raw!r}")
    if kind == "int":
        return int(float(raw))
    if kind == "float":
        return float(raw)
    return raw


def set_setting(settings, key: str, value: str) -> Tuple[bool, str]:
    """Aendert eine erlaubte Einstellung, speichert sie und wendet sie live an."""
    key = (key or "").strip()
    spec = _SETTING_SPECS.get(key)
    if spec is None:
        allowed = ", ".join(sorted(_SETTING_SPECS))
        return False, (
            f"'{key}' kann ich nicht selbst aendern. Erlaubt: {allowed}"
        )
    kind, lo, hi, allowed = spec
    try:
        new_value = _coerce(kind, value)
    except (OverflowError, ValueError, TypeError):
        return False, f"Ungueltiger Wert '{value}' fuer {key} (Typ {kind})."

    if kind in ("int", "float"):
        new_value = max(lo, min(hi, new_value))
    elif allowed:
        choice = str(new_value).strip().lower()
        if choice not in allowed:
            return False, (
                f"'{value}' ist fuer {key} nicht erlaubt. Erlaubt: "
                + ", ".join(allowed)
            )
        new_value = choice

    try:
        setattr(settings, key, new_value)
    except Exception as exc:
        return False, f"Konnte '{key}' nicht setzen: {exc}"
    try:
        settings.save()
    except Exception as exc:
        log.warning("Einstellung gespeichert fehlgeschlagen: %s", exc)

    hook = _LIVE_HOOKS.get(key)
    if hook is not None:
        try:
            hook(new_value)
        except Exception as exc:
            log.warning("Live-Anwendung von %s fehlgeschlagen: %s", key, exc)

    log.info("Einstellung '%s' -> %r (gespeichert)", key, new_value)
    return True, f"Einstellung '{key}' wurde auf {new_value} gesetzt."


def _pick_sapi_voice(female: bool, name: str = "") -> Tuple[bool, Optional[str], Optional[str]]:
    """Waehlt eine Windows-SAIP-Stimme nach Geschlecht/Name. (id, label)."""
    try:
        import pyttsx3
    except ImportError:
        return False, None, None
    try:
        eng = pyttsx3.init()
        voices = eng.getProperty("voices")
        try:
            eng.stop()
        except Exception:
            pass
    except Exception:
        return False, None, None
    if not voices:
        return False, None, None

    def is_female(vname: str) -> bool:
        low = vname.lower()
        # espeak-ng unter Linux heisst z. B. "german+f1" (weiblich).
        return any(k in low for k in ("hedda", "katja", "anna", "zira",
                                      "female", "frau", "weiblich")) or "+f" in low

    def is_male(vname: str) -> bool:
        low = vname.lower()
        return any(k in low for k in ("stefan", "david", "mark",
                                      "male", "maennlich", "männlich", "mann")) or (
            "+m" in low  # espeak-ng: "german+m3"
        )

    candidates = []
    for v in voices:
        vid = str(v.id)
        vname = str(v.name)
        low = vname.lower()
        if name:
            if name in low or name in vid.lower():
                candidates.append((vid, vname))
        elif female and is_female(vname):
            candidates.append((vid, vname))
        elif (not female) and is_male(vname):
            candidates.append((vid, vname))
    if not candidates:
        # Notfalls irgendeine Stimme zurueckgeben.
        v = voices[0]
        return True, str(v.id), str(v.name)
    return True, candidates[0][0], candidates[0][1]


def set_voice(settings, preference: str) -> Tuple[bool, str]:
    """Aendert Jarvis' Stimme ueber Geschlecht oder Namen (z.B. 'weiblich').

    Nutzt bei Piper eine passende neuronale Stimme; falls diese nicht installiert
    ist und Downloads deaktiviert sind, wird automatisch auf die System-Stimme
    (Windows: SAPI, Linux: espeak-ng) umgeschaltet.
    """
    pref = (preference or "").strip().lower()
    engine = (getattr(settings, "tts_engine", "piper") or "piper").lower()
    is_female = pref in ("weiblich", "female", "frau", "weibliche", "mädchen", "maedchen")
    is_male = pref in ("männlich", "maennlich", "male", "mann", "männliche", "maennliche")

    if engine == "piper":
        from jarvis.tts.piper_voice import PIPER_VOICES

        if is_female:
            target = next((v for v in PIPER_VOICES if "weiblich" in v[1].lower()), None)
        elif is_male:
            target = next((v for v in PIPER_VOICES if "männlich" in v[1].lower()), None)
        else:
            target = next(
                (v for v in PIPER_VOICES
                 if pref in v[0].lower() or pref in v[1].lower()),
                None,
            )
        if target is None:
            return False, "Keine passende Piper-Stimme gefunden."
        voice_name = target[0]
        label = target[1]

        from jarvis.config.settings import piper_dir
        from jarvis.tts.piper_voice import PiperTTS

        try:
            pt = PiperTTS(piper_dir(), voice_name, allow_downloads=settings.allow_downloads)
        except Exception as exc:
            log.warning("Piper-Stimme '%s' konnte nicht geladen werden: %s",
                        voice_name, exc, exc_info=True)
            return False, f"Piper-Stimme '{label}' konnte nicht geladen werden: {exc}"
        if not pt.files_present() and not settings.allow_downloads:
            # Nicht installiert und keine Downloads -> auf Windows-Stimme ausweichen.
            ok, sid, sname = _pick_sapi_voice(is_female)
            if ok:
                settings.tts_engine = "sapi"
                settings.tts_voice_id = sid
                try:
                    settings.save()
                except Exception as exc:
                    log.warning("Einstellung gespeichert fehlgeschlagen: %s",
                                exc, exc_info=True)
                _fire_hook("tts_engine", "sapi")
                _fire_hook("tts_voice_id", sid)
                return True, (
                    f"Neuronale Stimme '{label}' ist nicht installiert (Downloads aus). "
                    f"Ich nutze daher die System-Stimme '{sname}'."
                )
            return False, (
                f"Die Stimme '{label}' ist nicht installiert und automatische Downloads "
                f"sind deaktiviert. Aktiviere Downloads in den Einstellungen."
            )
        res = set_setting(settings, "piper_voice", voice_name)
        if not res[0]:
            return res
        if pt.files_present():
            return True, f"Stimme geaendert auf '{label}'."
        return True, (
            f"Stimme wird auf '{label}' gesetzt (wird beim naechsten Sprechen "
            f"einmalig heruntergeladen)."
        )

    if engine == "edge":
        from jarvis.tts.edge_tts import EDGE_VOICES

        if is_female:
            target = next((v[0] for v in EDGE_VOICES if "weiblich" in v[1]), None)
        elif is_male:
            target = next(
                (v[0] for v in EDGE_VOICES
                 if "männlich" in v[1] or "maennlich" in v[1]),
                None,
            )
        else:
            target = next(
                (v[0] for v in EDGE_VOICES
                 if pref in v[0].lower() or pref in v[1].lower()),
                None,
            )
        if target is None:
            return False, "Keine passende Edge-Stimme gefunden."
        res = set_setting(settings, "tts_edge_voice", target)
        if not res[0]:
            return res
        return True, f"Stimme auf Edge '{target}' gesetzt."

    if engine == "kokoro":
        from jarvis.tts.kokoro_tts import KOKORO_VOICES

        if is_female:
            return False, (
                "Kokoro hat derzeit nur eine maennliche deutsche Stimme ('Martin'). "
                "Fuer eine weibliche Stimme bitte Edge (z.B. Katja) oder Piper (Ramona) waehlen."
            )
        target = next(
            (v for v in KOKORO_VOICES
             if pref in v[0].lower() or pref in v[1].lower()),
            KOKORO_VOICES[0],
        )
        res = set_setting(settings, "kokoro_voice", target[0])
        if not res[0]:
            return res
        return True, f"Stimme auf Kokoro '{target[1]}' gesetzt."

    # SAPI-Pfad: 'weiblich'/'maennlich' sind Geschlechter, kein Stimmname.
    ok, sid, sname = _pick_sapi_voice(
        is_female, "" if (is_female or is_male) else pref)
    if not ok:
        return False, ("Keine System-Stimme verfuegbar (pyttsx3 bzw. espeak-ng "
                       "fehlt?).")
    res = set_setting(settings, "tts_voice_id", sid)
    if not res[0]:
        return res
    return True, f"System-Stimme auf '{sname}' gesetzt."


def _fire_hook(key: str, value: Any) -> None:
    hook = _LIVE_HOOKS.get(key)
    if hook is not None:
        try:
            hook(value)
        except Exception as exc:
            log.warning("Live-Anwendung von %s fehlgeschlagen: %s", key, exc)
