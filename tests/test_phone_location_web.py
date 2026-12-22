"""Test: WebView-Standort der Jarvis-App hat Vorrang, nur frische Daten zaehlen."""
from __future__ import annotations

import sys
import time

sys.path.insert(0, ".")


def test_phone_location_web_fresh_and_stale():
    from jarvis import phone_location as pl

    pl.clear_web_location()
    assert pl.get_web_location() == (None, "")

    ok, err = pl.store_web_location(52.52, 13.405, 25, int(time.time() * 1000))
    assert ok, err
    loc, err = pl.get_web_location()
    assert loc and loc["lat"] == 52.52 and loc["lon"] == 13.405
    assert loc["fresh"] is True and loc["acc"] == 25.0 and err == ""

    # Ohne Begleit-App/ADB wird der frische WebView-Standort direkt genutzt.
    old_adb, old_http = pl._get_via_adb, pl._get_via_http
    pl._get_via_adb = lambda: (None, "kein adb")
    pl._get_via_http = lambda: (None, "keine app")
    try:
        got, err = pl.get_phone_location()
        assert got and got["lat"] == 52.52 and got["provider"] == "webview"
        assert err == ""
    finally:
        pl._get_via_adb, pl._get_via_http = old_adb, old_http

    # Zu alter Standort wird abgelehnt.
    old = int((time.time() - 900) * 1000)
    ok, err = pl.store_web_location(52.52, 13.405, 25, old)
    assert not ok and "zu alt" in err.lower()

    # Ohne Web-Standort greift der Fallback.
    pl.clear_web_location()
    pl._get_via_adb = lambda: ({"lat": 1.0, "lon": 2.0, "acc": 5.0}, "")
    pl._get_via_http = lambda: (None, "keine app")
    try:
        got, err = pl.get_phone_location()
        assert got and got["lat"] == 1.0 and err == ""
    finally:
        pl._get_via_adb, pl._get_via_http = old_adb, old_http

    assert pl.store_web_location(999, 0)[0] is False
    assert pl.store_web_location("x", "y")[0] is False


if __name__ == "__main__":
    test_phone_location_web_fresh_and_stale()
    print("test_phone_location_web OK")
