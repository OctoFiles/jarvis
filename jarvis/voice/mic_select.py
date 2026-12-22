"""Mikrofon-Auswahl: findet das Aufnahmegeraet, das wirklich Signal liefert.

Windows nummeriert Audiogeraete bei jedem An- und Abstöpseln neu, und
deaktivierte Endpunkte liefern reines Quantisierungsrauschen (peak 1-2).
Ein fester ``mic_device_index`` zeigt deshalb nach kurzer Zeit auf ein
voellig anderes Geraet. Dieses Modul loest Geraete primaer ueber den Namen
auf und prueft beim Oeffnen, ob tatsaechlich Ton ankommt.
"""
from __future__ import annotations

from typing import Optional

import numpy as np

# So heissen Loopback-Geraete ("Mitschnitt des Ausgangs"). Sie liefern zwar
# Ton, aber kein gesprochenes Kommando - fuer das Wake-Word unbrauchbar.
LOOPBACK_HINTS = (
    "stereomix", "stereo mix", "loopback", "what u hear",
    "was sie hoeren", "wave out mix", "sum",
)

# Ein echtes Mikrofon liefert im Raum mindestens ein paar dutzend LSB
# Rauschen. Alles darunter (peak <= 8) ist digitales Nichts.
SILENCE_PEAK = 8

# Reihenfolge der Oeffnungsversuche: WDM-KS braucht oft 48 kHz Stereo.
ATTEMPTS = ((48000, 2), (44100, 2), (48000, 1), (16000, 1))


def is_loopback(name: str) -> bool:
    lowered = (name or "").lower()
    return any(hint in lowered for hint in LOOPBACK_HINTS)


def input_devices(exclude_loopback: bool = False,
                  include_jack: bool = False) -> list[dict]:
    """Alle Eingabegeraete mit Index, Name, Host-API und Kanalzahl.

    Auf Linux liefert PortAudio neben den echten ALSA-/PipeWire-Geraeten eine
    Reihe virtueller JACK-Knoten (App-Ausgaenge, Monitore, z.B. "VLC media
    player" oder "Fresh 'n Rebel ... Analog Stereo"). Diese sind oft gar nicht
    mit dem Mikrofon verbunden. Ein per Name gespeichertes JACK-Geraet landete
    genau dort und das Wake-Word blieb stumm. JACK-Geraete werden deshalb
    standardmaessig uebersprungen; echte Mikrofone kommen ueber PipeWire/ALSA
    ("pipewire", "default" oder das ALSA-Hardwaregeraet).
    """
    try:
        import sounddevice as sd
        devices = sd.query_devices()
        hostapis = sd.query_hostapis()
    except Exception:  # noqa: BLE001
        return []
    result = []
    for index, dev in enumerate(devices):
        channels = int(dev.get("max_input_channels", 0) or 0)
        if channels <= 0:
            continue
        name = str(dev.get("name", "")).strip()
        if exclude_loopback and is_loopback(name):
            continue
        try:
            api = str(hostapis[int(dev.get("hostapi", 0))]["name"])
        except Exception:  # noqa: BLE001
            api = ""
        if not include_jack and "jack" in api.lower():
            continue
        result.append({
            "index": index,
            "name": name,
            "hostapi": api,
            "channels": channels,
            "rate": int(dev.get("default_samplerate", 44100) or 44100),
            "loopback": is_loopback(name),
        })
    return result


def measure(index: int, seconds: float = 0.7) -> Optional[dict]:
    """Nimmt kurz auf und liefert RMS/Peak - None, wenn nicht oeffenbar."""
    try:
        import sounddevice as sd
    except Exception:  # noqa: BLE001
        return None
    for rate, channels in ATTEMPTS:
        try:
            rec = sd.rec(int(rate * seconds), samplerate=rate,
                         channels=channels, dtype="int16", device=index)
            sd.wait()
        except Exception:  # noqa: BLE001
            continue
        if rec is None or rec.size == 0:
            continue
        data = rec.astype(np.float64)
        return {
            "index": index,
            "rate": rate,
            "channels": channels,
            "peak": int(np.abs(data).max()),
            "rms": float(np.sqrt(np.mean(data ** 2))),
        }
    return None


def resolve_index(name: str = "", index: int = -1,
                  devices: Optional[list[dict]] = None) -> Optional[int]:
    """Loest einen gespeicherten Namen (bevorzugt) oder Index auf."""
    devices = devices if devices is not None else input_devices()
    wanted = (name or "").strip().lower()
    if wanted:
        for dev in devices:
            if dev["name"].strip().lower() == wanted:
                return dev["index"]
        for dev in devices:
            if wanted in dev["name"].strip().lower():
                return dev["index"]
    if index is not None and int(index) >= 0:
        for dev in devices:
            if dev["index"] == int(index):
                return dev["index"]
        # Index existiert nicht (mehr) in der aktuellen Liste.
        return None
    return None


def rank(seconds: float = 0.7, exclude_loopback: bool = True) -> list[dict]:
    """Misst alle Geraete und sortiert sie nach tatsaechlichem Signal."""
    ranked = []
    for dev in input_devices(exclude_loopback=exclude_loopback):
        measured = measure(dev["index"], seconds)
        if not measured:
            continue
        ranked.append({**dev, **{k: v for k, v in measured.items()
                                 if k != "index"}})
    ranked.sort(key=lambda item: item["rms"], reverse=True)
    return ranked


def pick_best(seconds: float = 0.7) -> Optional[dict]:
    """Bestes Geraet mit echtem Signal, sonst None."""
    for dev in rank(seconds):
        if dev["peak"] >= SILENCE_PEAK:
            return dev
    return None
