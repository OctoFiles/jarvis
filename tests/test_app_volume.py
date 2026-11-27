# -*- coding: utf-8 -*-
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from jarvis.tools import app_control_extra as ace


def test_list_audio_apps():
    ok, msg = ace.list_audio_apps()
    assert isinstance(ok, bool) and msg
    print("list_audio_apps:", msg.splitlines()[0] if msg else "(leer)")


def test_set_volume_unknown_app():
    ok, msg = ace.set_app_volume("gibt_es_nicht_xyz_123", 50)
    assert not ok
    print("unbekannte App abgefangen:", msg.splitlines()[0][:70])


def test_mute_unknown_app():
    ok, msg = ace.mute_app("gibt_es_nicht_xyz_123", "on")
    assert not ok
    print("mute unbekannt OK")


def test_radio_validation():
    ok, msg = ace.set_radio("infrarot", "on")
    assert not ok and "Unbekanntes Geraet" in msg
    print("radio-Validierung OK")
    # Echter WLAN-Status-Lesetest nur, wenn Hardware vorhanden:
    try:
        radios = ace._list_radios()
        kinds = [str(r.kind) for r in radios]
        print("Radios gefunden:", kinds)
    except Exception as exc:
        print("Radio-API nicht verfuegbar:", exc)


def test_registry():
    from jarvis.config.settings import Settings
    from jarvis.tools.registry import ToolRegistry
    reg = ToolRegistry(Settings())
    for name in ("set_app_volume", "mute_app", "list_audio_apps", "set_radio"):
        assert reg.get(name) is not None, name
    print("Registry OK")


if __name__ == "__main__":
    test_list_audio_apps()
    test_set_volume_unknown_app()
    test_mute_unknown_app()
    test_radio_validation()
    test_registry()
    print("APP VOLUME / RADIO TEST OK")
