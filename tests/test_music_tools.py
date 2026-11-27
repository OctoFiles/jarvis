"""Job 6.2 + einfache Musiksteuerung: WMI-Helligkeit + lokale Musik (QMediaPlayer).

Laeuft als eigenstaendiges Skript (Projekt-Konvention, siehe tests/test_core.py):
  python tests/test_music_tools.py
"""
import os
import sys
import tempfile

os.environ["QT_QPA_PLATFORM"] = "offscreen"
sys.path.insert(0, ".")

from PySide6.QtWidgets import QApplication

app = QApplication(sys.argv)

from jarvis.config.settings import Settings
from jarvis.tools import media, screen_tools
from jarvis.tools.registry import TIER_MODIFY, TIER_READ, ToolRegistry


# ---------------------------------------------------------------------------
# 1) WMI-Helligkeit: get/set/adjust mit gemocktem WMI-Layer
# ---------------------------------------------------------------------------
orig_wmi_brightness = screen_tools._wmi_brightness
orig_wmi_set_brightness = screen_tools._wmi_set_brightness

screen_tools._wmi_brightness = lambda: 42
ok, msg = screen_tools.get_brightness()
assert ok is True and "42" in msg, (ok, msg)

screen_tools._wmi_set_brightness = lambda level: True
ok, msg = screen_tools.set_brightness(50)
assert ok is True and "WMI" in msg, (ok, msg)

screen_tools._wmi_brightness = lambda: 40
ok, msg = screen_tools.adjust_brightness(5)
assert ok is True and "WMI" in msg, (ok, msg)

# Fallback: WMI nicht verfuegbar -> Twinkle-Pfad (Twinkle exe fehlt in Tests).
screen_tools._wmi_brightness = lambda: None
screen_tools._wmi_set_brightness = lambda level: False
ok, msg = screen_tools.set_brightness(50)
assert ok is False, (ok, msg)
ok, msg = screen_tools.adjust_brightness(5)
assert ok is False, (ok, msg)

screen_tools._wmi_brightness = orig_wmi_brightness
screen_tools._wmi_set_brightness = orig_wmi_set_brightness

# ---------------------------------------------------------------------------
# 2) Einfache Musiksteuerung ueber die lokalen Tool-Funktionen (QMediaPlayer)
# ---------------------------------------------------------------------------
class _FakePlayer:
    def __init__(self) -> None:
        self.played_paths: list = []
        self.paused = False
        self.stopped = False

    def play(self, path: str) -> bool:
        self.played_paths.append(path)
        return True

    def pause(self) -> bool:
        self.paused = True
        return True

    def resume(self) -> bool:
        self.paused = False
        return True

    def stop(self) -> bool:
        self.stopped = True
        return True

    def next(self) -> bool:
        self.stopped = True
        return True


fake_player = _FakePlayer()
media.get_player = lambda: fake_player

fd, tmp_path = tempfile.mkstemp(suffix=".mp3")
os.close(fd)
os.unlink(tmp_path)  # Datei muss existieren, damit play() die Pfad-Pruefung passiert
with open(tmp_path, "w", encoding="utf-8") as fh:
    fh.write("x")

ok, msg = media.play_local_music(tmp_path)
assert ok is True, (ok, msg)
assert fake_player.played_paths == [tmp_path], fake_player.played_paths

ok, msg = media.pause_local_music()
assert ok is True, (ok, msg)
ok, msg = media.resume_local_music()
assert ok is True, (ok, msg)
ok, msg = media.stop_local_music()
assert ok is True, (ok, msg)
ok, msg = media.next_local_music()
assert ok is True, (ok, msg)

ok, msg = media.play_local_music("")
assert ok is False, (ok, msg)
ok, msg = media.play_local_music("/definitely/not/existing.mp3")
assert ok is False, (ok, msg)

import os as _os

_os.remove(tmp_path)

# ---------------------------------------------------------------------------
# 3) Registry: neue Werkzeuge registriert und klassifiziert
# ---------------------------------------------------------------------------
registry = ToolRegistry(Settings())
for name in ("get_brightness", "play_local_music", "pause_local_music",
             "resume_local_music", "stop_local_music", "next_local_music"):
    tool = registry.get(name)
    assert tool is not None, f"{name} muss registriert sein"
    assert tool.tier in (TIER_MODIFY, TIER_READ), (name, tool.tier)

assert registry.get("get_brightness").tier == TIER_READ, "get_brightness muss lesen (Tier 1)"
for name in ("play_local_music", "pause_local_music", "resume_local_music",
             "stop_local_music", "next_local_music"):
    assert registry.get(name).tier == TIER_MODIFY, (name, "Tier 2 erwartet")

ok, err = registry.validate("play_local_music", {"path": "C:\\music\\song.mp3"})
assert ok, err
ok, err = registry.validate("pause_local_music", {})
assert ok, err

print("ALL JOB 6.2 + MUSIC TESTS OK - WMI-Helligkeit, lokale Musik (QMediaPlayer), Registry")
