"""App-spezifische Lautstaerke und Funk-Schalter (WLAN/Bluetooth).

Windows: App-Volumen ueber pycaw (Core Audio Sessions), Funk ueber die
WinRT-Radio-API (winsdk).
Linux (Nobara/CachyOS): App-Volumen ueber ``pactl`` (PipeWire-Sink-Inputs),
Funk ueber ``nmcli``/``bluetoothctl``/``rfkill`` - alles in
``jarvis.utils.platform_compat``.
"""
from __future__ import annotations

from typing import List, Optional, Tuple

from jarvis.utils import platform_compat
from jarvis.utils.logger import log

_APP_ALIASES = {
    "chrome browser": ("chrome",),
    "google chrome": ("chrome",),
    "chromium browser": ("chromium",),
    "edge": ("msedge",),
    "microsoft edge": ("msedge",),
    "mozilla": ("firefox",),
    "feuerfuchs": ("firefox",),
    "brave browser": ("brave",),
    "opera browser": ("opera",),
    "vivaldi browser": ("vivaldi",),
    "dateien": ("explorer",),
    "ordner": ("explorer",),
    "windows explorer": ("explorer",),
    "editor": ("notepad",),
    "notizblock": ("notepad",),
    "texteditor": ("notepad",),
    "vs code": ("code",),
    "vscode": ("code",),
    "visual studio code": ("code",),
    "vlc player": ("vlc",),
}


def _target_names(app_name: str) -> Tuple[str, Tuple[str, ...]]:
    target = str(app_name or "").strip().lower().removesuffix(".exe")
    if not target:
        return "", ()
    return target, (target,) + tuple(_APP_ALIASES.get(target, ()))


# ----------------------------------------------------------------------
# Per-App-Lautstaerke (pycaw)
# ----------------------------------------------------------------------
def _get_sessions():
    from comtypes import CLSCTX_ALL
    from pycaw.pycaw import AudioUtilities, IAudioEndpointVolume  # noqa: F401

    return AudioUtilities.GetAllSessions()


def _session_matches(session, app_name: str) -> bool:
    try:
        proc = session.Process
        name = (proc.name() or "").strip().lower()
    except Exception as exc:
        log.debug("Audio-Session ohne Prozessname: %s", exc, exc_info=True)
        return False
    target, wanted = _target_names(app_name)
    if not target or not name:
        return False
    base = name.removesuffix(".exe")
    if not base:
        return False
    return base in wanted


def list_audio_apps() -> Tuple[bool, str]:
    """Listet Apps mit aktiver Audio-Session inkl. Lautstaerke auf."""
    if platform_compat.IS_LINUX:
        return platform_compat.list_audio_apps()
    try:
        sessions = _get_sessions()
    except Exception as exc:
        return False, f"Audio-Sessions nicht verfuegbar: {exc}"
    if not sessions:
        return True, "Zurzeit laufen keine Apps mit Audio-Ausgabe."
    lines = []
    for s in sessions:
        try:
            name = s.Process.name()
            vol = int(round(s.SimpleAudioVolume.GetMasterVolume() * 100))
            muted = s.SimpleAudioVolume.GetMute()
            status = " [stumm]" if muted else ""
            lines.append(f"{name}: {vol}%{status}")
        except Exception as exc:
            log.debug("Audio-Session nicht lesbar: %s", exc, exc_info=True)
            continue
    if not lines:
        return True, "Keine steuerbaren Audio-Apps gefunden."
    return True, "Apps mit Lautstaerke:\n" + "\n".join(lines)


def _find_session(app_name: str):
    for s in _get_sessions():
        if _session_matches(s, app_name):
            return s
    return None


def _process_running(app_name: str) -> bool:
    """Prueft ueber psutil, ob ein Prozess mit diesem Namen ueberhaupt laeuft."""
    try:
        import psutil
    except Exception as exc:
        log.warning("psutil nicht verfuegbar: %s", exc, exc_info=True)
        return False
    target, wanted = _target_names(app_name)
    if not target:
        return False
    for proc in psutil.process_iter(["name"]):
        try:
            name = (proc.info.get("name") or "").strip().lower().removesuffix(".exe")
        except Exception as exc:
            log.warning("Prozess-Name nicht lesbar: %s", exc, exc_info=True)
            continue
        if name and name in wanted:
            return True
    return False


def set_app_volume(app_name: str, volume: float) -> Tuple[bool, str]:
    """Setzt die Lautstaerke einer einzelnen App (0-100).

    Wichtig: Die App muss GERADE Ton abspielen (aktive Audio-Session),
    sonst kann Windows die App-Lautstaerke nicht setzen.
    """
    try:
        volume = max(0, min(100, int(float(volume))))
    except (OverflowError, TypeError, ValueError):
        return False, "'volume' muss zwischen 0 und 100 liegen."
    if platform_compat.IS_LINUX:
        # Alias aufloesen ("chrome browser" -> "chrome"), sonst findet
        # pactl die Audio-Session nicht.
        _target, candidates = _target_names(app_name)
        result = (False, f"Keine laufende Audio-Session fuer '{app_name}' gefunden.")
        for candidate in candidates or (app_name,):
            result = platform_compat.set_app_volume(candidate, volume)
            if result[0]:
                return True, result[1]
        return result
    try:
        session = _find_session(app_name)
        if session is None:
            listing_ok, listing = list_audio_apps()
            hint = listing if listing_ok else ""
            if _process_running(app_name):
                return False, (
                    f"'{app_name}' ist zwar gestartet, spielt aber GERADE KEINEN Ton. "
                    f"Die App-Lautstaerke ist nur waehrend einer Wiedergabe einstellbar "
                    f"(z.B. Video/P Musik starten). "
                    f"Steuerbare Audio-Apps: {hint}"
                )
            return False, (
                f"'{app_name}' konnte ich nicht als laufende Audio-App finden. "
                f"Sie muss gerade Ton abspielen. "
                f"Steuerbare Audio-Apps: {hint}"
            )
        session.SimpleAudioVolume.SetMasterVolume(volume / 100.0, None)
        actual = int(round(session.SimpleAudioVolume.GetMasterVolume() * 100))
        return True, f"Lautstaerke von {session.Process.name()} auf {actual}% gesetzt."
    except Exception as exc:
        return False, f"Lautstaerke konnte nicht gesetzt werden: {exc}"


def get_active_window_name() -> str:
    """Liefert den Prozessnamen (ohne .exe) des aktuell aktiven Fensters."""
    if platform_compat.IS_LINUX:
        pid = platform_compat.active_window_pid()
        if not pid:
            return ""
        try:
            import psutil

            return (psutil.Process(pid).name() or "").removesuffix(".exe")
        except Exception as exc:
            log.debug("Aktives Fenster nicht lesbar: %s", exc)
            return ""
    try:
        import win32gui
        import win32process
        import psutil
    except Exception as exc:
        log.warning("Fenster-Info nicht verfuegbar: %s", exc, exc_info=True)
        return ""
    try:
        hwnd = win32gui.GetForegroundWindow()
        if not hwnd:
            return ""
        _, pid = win32process.GetWindowThreadProcessId(hwnd)
        proc = psutil.Process(pid)
        return (proc.name() or "").removesuffix(".exe")
    except Exception as exc:
        log.warning("Aktives Fenster konnte nicht ermittelt werden: %s",
                    exc, exc_info=True)
        return ""


def set_active_window_volume(volume: float) -> Tuple[bool, str]:
    """Setzt die Lautstaerke des AKTUELL aktiven Fensters (z.B. Browser)."""
    try:
        volume = max(0, min(100, int(float(volume))))
    except (OverflowError, TypeError, ValueError):
        return False, "'volume' muss zwischen 0 und 100 liegen."
    app = get_active_window_name()
    if not app:
        return False, (
            "Ich konnte das aktive Fenster nicht bestimmen. "
            "Nenne bitte die App beim Namen, z.B. 'Brave'."
        )
    ok, msg = set_app_volume(app, volume)
    if ok:
        return True, f"Aktives Fenster ({app}): {msg}"
    # App laeuft, spielt aber evtl. keinen Ton -> hilfreiche Erklaerung.
    return False, f"{msg} (Aktives Fenster: {app})"


def mute_app(app_name: str, muted: str = "on") -> Tuple[bool, str]:
    """Stellt eine einzelne App stumm ('on') oder schaltet Ton wieder an ('off')."""
    should_mute = str(muted or "on").lower() in ("on", "true", "1", "ja", "an", "stumm")
    if platform_compat.IS_LINUX:
        _target, candidates = _target_names(app_name)
        result = (False, f"Keine laufende Audio-Session fuer '{app_name}' gefunden.")
        for candidate in candidates or (app_name,):
            result = platform_compat.mute_app(candidate, should_mute)
            if result[0]:
                return result
        return result
    try:
        session = _find_session(app_name)
        if session is None:
            return False, f"Keine laufende Audio-Session fuer '{app_name}' gefunden."
        session.SimpleAudioVolume.SetMute(bool(should_mute), None)
        state = "stummgeschaltet" if should_mute else "entstummt"
        return True, f"{session.Process.name()} {state}."
    except Exception as exc:
        return False, f"Mute fehlgeschlagen: {exc}"


# ----------------------------------------------------------------------
# System-Master-Lautstaerke (pycaw, Windows Core Audio Endpoint)
# ----------------------------------------------------------------------
def _endpoint_volume():
    from pycaw.pycaw import AudioUtilities

    return AudioUtilities.GetSpeakers().EndpointVolume


def get_system_volume() -> Tuple[bool, str]:
    """Liefert die aktuelle System-Master-Lautstaerke (0-100) und Stumm-Status."""
    if platform_compat.IS_LINUX:
        return platform_compat.get_system_volume()
    try:
        vol = _endpoint_volume()
        level = int(round(vol.GetMasterVolumeLevelScalar() * 100))
        muted = vol.GetMute()
        status = " [stumm]" if muted else ""
        return True, f"System-Lautstaerke: {level}%{status}."
    except Exception as exc:
        return False, f"System-Lautstaerke nicht lesbar: {exc}"


def set_system_volume(volume) -> Tuple[bool, str]:
    """Setzt die SYSTEM-Master-Lautstaerke (0-100), nicht nur eine einzelne App."""
    try:
        volume = max(0, min(100, int(float(volume))))
    except (OverflowError, TypeError, ValueError):
        return False, "'volume' muss zwischen 0 und 100 liegen."
    if platform_compat.IS_LINUX:
        return platform_compat.set_system_volume(volume)
    try:
        vol = _endpoint_volume()
        vol.SetMasterVolumeLevelScalar(volume / 100.0, None)
        if volume == 0:
            vol.SetMute(True, None)
        else:
            vol.SetMute(False, None)
        actual = int(round(vol.GetMasterVolumeLevelScalar() * 100))
        return True, f"System-Lautstaerke auf {actual}% gesetzt."
    except Exception as exc:
        return False, f"System-Lautstaerke konnte nicht gesetzt werden: {exc}"


def mute_system(muted: str = "on") -> Tuple[bool, str]:
    """Stellt das gesamte System stumm ('on') oder schaltet den Ton wieder an ('off')."""
    should_mute = str(muted or "on").lower() in ("on", "true", "1", "ja", "an", "stumm")
    if platform_compat.IS_LINUX:
        return platform_compat.mute_system(should_mute)
    try:
        vol = _endpoint_volume()
        vol.SetMute(bool(should_mute), None)
        state = "stummgeschaltet" if should_mute else "entstummt"
        return True, f"System-Ton {state}."
    except Exception as exc:
        return False, f"System-Stumm nicht moeglich: {exc}"
# ----------------------------------------------------------------------
RADIO_TIMEOUT = 10.0


def _run_async(factory, timeout: float = RADIO_TIMEOUT):
    import asyncio

    async def _guarded():
        return await asyncio.wait_for(factory(), timeout)

    return asyncio.run(_guarded())


def _list_radios() -> List[object]:
    def _factory():
        from winsdk.windows.devices.radios import Radio

        return Radio.get_radios_async()

    return list(_run_async(_factory))


def _radio_kind_matches(radio, kind: str) -> bool:
    from winsdk.windows.devices.radios import RadioKind

    try:
        value = radio.kind
    except Exception as exc:
        log.warning("Funk-Typ nicht lesbar: %s", exc, exc_info=True)
        return False
    wanted = RadioKind.WI_FI if kind == "wifi" else RadioKind.BLUETOOTH
    try:
        if int(value) == int(wanted):
            return True
    except (TypeError, ValueError):
        pass
    name = str(getattr(value, "name", "") or value).strip().lower()
    name = name.replace("-", "_").replace(" ", "_")
    if kind == "wifi":
        return name in ("wifi", "wi_fi", "wlan")
    return name in ("bluetooth",)


def set_radio(device: str, enabled: str) -> Tuple[bool, str]:
    """Schaltet WLAN oder Bluetooth ein/aus (device: 'wlan'|'bluetooth')."""
    kind = str(device or "").strip().lower()
    alias = {"wlan": "wifi", "wifi": "wifi", "w-lan": "wifi",
             "bluetooth": "bluetooth", "bt": "bluetooth"}
    kind = alias.get(kind)
    if kind is None:
        return False, "Unbekanntes Geraet. Erlaubt: 'wlan' oder 'bluetooth'."
    turn_on = str(enabled or "").lower() in ("on", "an", "ein", "true", "1", "enable")
    label = "WLAN" if kind == "wifi" else "Bluetooth"

    if platform_compat.IS_LINUX:
        return platform_compat.set_radio(kind, turn_on)

    import asyncio

    try:
        from winsdk.windows.devices.radios import (Radio, RadioAccessStatus,
                                                   RadioState)
    except Exception as exc:
        return False, f"Funkschnittstellen nicht verfuegbar: {exc}"

    async def _apply():
        radios = list(await Radio.get_radios_async())
        found = None
        for radio in radios:
            if _radio_kind_matches(radio, kind):
                found = radio
                break
        if found is None:
            return None
        target = RadioState.ON if turn_on else RadioState.OFF
        access = await found.set_state_async(target)
        state = found.state
        if state != target:
            await asyncio.sleep(0.5)
            state = found.state
        return access, state, target

    try:
        result = _run_async(_apply)
    except Exception as exc:
        return False, f"Umschalten fehlgeschlagen: {exc}"

    if result is None:
        return False, f"Keine {kind.upper()}-Hardware gefunden."
    access, state, target = result
    if access != RadioAccessStatus.ALLOWED:
        # Windows verweigert den Schalter (Flugmodus/Richtlinie/Nutzer).
        return False, (
            f"{label} konnte nicht {'ein' if turn_on else 'aus'}geschaltet werden "
            "(moeglicherweise Flugmodus oder Gruppenrichtlinie)."
        )
    if state != target:
        return False, (
            f"{label} konnte nicht {'ein' if turn_on else 'aus'}geschaltet werden "
            "(moeglicherweise Flugmodus oder Gruppenrichtlinie)."
        )
    return True, f"{label} ist jetzt {'eingeschaltet' if turn_on else 'ausgeschaltet'}."
