"""Mikrofon-Endpunkte unter Windows pruefen und (de)aktivieren.

Hintergrund: Der Wake-Word-Standby bekommt nur Stille, weil Windows aktuell
KEIN aktives Aufnahmegeraet hat (SteelSeries-Sonar-Mikrofon ist "deaktiviert",
das Realtek-Mikrofon ist nicht angeschlossen).

Aufruf:
    venv/Scripts/python.exe tools/mic_fix.py --list
    venv/Scripts/python.exe tools/mic_fix.py --enable-capture
    venv/Scripts/python.exe tools/mic_fix.py --disable-capture   (Rueckbau)
"""
from __future__ import annotations

import argparse

import comtypes
from comtypes import CLSCTX_ALL
from pycaw.api.mmdeviceapi import IMMEndpoint
from pycaw.api.policyconfig import IPolicyConfig
from pycaw.constants import AudioDeviceState, CLSID_CPolicyConfigClient
from pycaw.pycaw import AudioUtilities


def _rows() -> list[tuple[object, str, str, int]]:
    rows = []
    for dev in AudioUtilities.GetAllDevices():
        try:
            flow = AudioUtilities.GetEndpointDataFlow(dev.id, outputType=0)
        except Exception:  # noqa: BLE001
            flow = "?"
        rows.append((dev, str(dev.FriendlyName), flow, int(dev.state.value)
                     if hasattr(dev.state, "value") else 0))
    return rows


def _policy() -> object:
    return comtypes.CoCreateInstance(
        CLSID_CPolicyConfigClient, IPolicyConfig, CLSCTX_ALL
    )


def main() -> int:
    parser = argparse.ArgumentParser()
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--list", action="store_true")
    group.add_argument("--enable-capture", action="store_true")
    group.add_argument("--disable-capture", action="store_true")
    args = parser.parse_args()

    comtypes.CoInitialize()
    rows = _rows()

    if args.list:
        for _dev, name, flow, state in rows:
            print(f"{state} | {flow:9} | {name}")
        return 0

    visible = bool(args.enable_capture)
    policy = _policy()
    changed = 0
    for dev, name, flow, state in rows:
        if flow != "eCapture":
            continue
        if visible and state == AudioDeviceState.Active.value:
            continue
        if not visible and state == AudioDeviceState.Disabled.value:
            continue
        try:
            hr = policy.SetEndpointVisibility(dev.id, visible)
        except Exception as exc:  # noqa: BLE001
            print(f"  FEHLER {name}: {exc}")
            continue
        print(f"  {'aktiviert' if visible else 'deaktiviert'}: {name} (HRESULT {hr:#x})")
        changed += 1
    print(f"{changed} Aufnahmegeraet(e) angepasst.")
    print("--- danach ---")
    for _dev, name, flow, state in _rows():
        if flow == "eCapture":
            print(f"{state} | {name}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
