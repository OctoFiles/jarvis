"""Tests: Headless-Backend vergiftet GUI-Kindprozesse nicht mit offscreen.

Der headless Backend-Prozess braucht ``QT_QPA_PLATFORM=offscreen`` nur fuer
seine eigene Qt-Instanz. Blieb die Variable in ``os.environ``, erbten
``xdg-open``/``kde-open`` sie und starteten Kate/Dolphin unsichtbar im
Offscreen-Modus. Die Helfer in ``jarvis.main`` setzen den Marker nur, wenn
sie ihn selbst gesetzt haben, und entfernen ihn nach dem Oberflaechen-Aufbau
wieder.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


def test_sets_offscreen_only_when_unset(monkeypatch):
    from jarvis.main import _set_headless_qt_platform

    monkeypatch.delenv("QT_QPA_PLATFORM", raising=False)
    assert _set_headless_qt_platform() is True
    assert os.environ["QT_QPA_PLATFORM"] == "offscreen"
    # Ein zweiter Aufruf uebernimmt keinen fremd gesetzten Wert.
    assert _set_headless_qt_platform() is False


def test_cleanup_removes_self_set_marker(monkeypatch):
    from jarvis.main import _clear_headless_qt_platform, _set_headless_qt_platform

    monkeypatch.delenv("QT_QPA_PLATFORM", raising=False)
    was_set = _set_headless_qt_platform()
    assert was_set is True
    _clear_headless_qt_platform(was_set)
    assert "QT_QPA_PLATFORM" not in os.environ


def test_cleanup_keeps_user_defined_platform(monkeypatch):
    from jarvis.main import _clear_headless_qt_platform, _set_headless_qt_platform

    monkeypatch.setenv("QT_QPA_PLATFORM", "wayland")
    assert _set_headless_qt_platform() is False
    _clear_headless_qt_platform(False)
    assert os.environ["QT_QPA_PLATFORM"] == "wayland"
