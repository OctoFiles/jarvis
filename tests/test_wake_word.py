import os
import sys

os.environ["QT_QPA_PLATFORM"] = "offscreen"
sys.path.insert(0, ".")

from jarvis.voice.controller import (
    contains_wake_word,
    strip_wake_word,
    normalize_for_wake,
)

assert contains_wake_word("Hey Jarvis, öffne Chrome")
assert contains_wake_word("hey jarvis öffne chrome bitte")
assert contains_wake_word("Jarvis was ist auf dem Bildschirm?")
assert contains_wake_word("HEY JARVIS!")
assert contains_wake_word("hey jarwis")  # ASR-Variante
assert not contains_wake_word("öffne Chrome bitte schnell")
assert not contains_wake_word("")
assert not contains_wake_word("der Service war gut")

remainder = strip_wake_word("Hey Jarvis, öffne Chrome", "jarvis")
assert remainder.lower().startswith("öffne chrome"), remainder
assert strip_wake_word("hey jarvis", "jarvis") == ""
assert strip_wake_word("Jarvis!", "jarvis") == ""
assert strip_wake_word("Jarvis, was läuft auf dem Bildschirm?", "jarvis").startswith("was läuft")

# --- OrbWidget ---
from PySide6.QtWidgets import QApplication

app = QApplication(sys.argv)

from jarvis.gui.orb_widget import OrbWidget

orb = OrbWidget()
for state in ("idle", "listening", "thinking", "speaking", "quatsch"):
    orb.set_state(state)
assert orb.state() == "idle"
orb.set_state("listening")
app.processEvents()

# --- SoundPlayer ---
from jarvis.config.settings import Settings
from jarvis.utils.sound import SoundPlayer
from jarvis.utils.helpers import project_root

player = SoundPlayer()
sound_path = os.path.join(project_root(), "sounds", "ja_sir.mp3")
if os.path.isfile(sound_path):
    if player.available:
        played = player.play_file(sound_path)
        assert played, "Sound sollte abspielbar sein"
else:
    # Asset fehlt in diesem Checkout - die App faellt dann automatisch
    # auf den TTS-Satz "Ja?" zurueck, also kein Fehler.
    print("HINWEIS: sounds/ja_sir.mp3 fehlt - TTS-Fallback wird genutzt.")

# --- Settings runde trip ---
# WICHTIG: in eine TEMPORAERE Config schreiben! Der Speicherweg war frueher
# die echte config.json - der Test haette API-Key/Passwort/Modell
# ueberschreiben koennen.
import tempfile

import jarvis.config.settings as settings_mod

_tmp_dir = tempfile.mkdtemp(prefix="jarvis_test_cfg_")
_tmp_cfg = os.path.join(_tmp_dir, "config.json")
_orig_config_path = settings_mod.config_path
settings_mod.config_path = lambda: _tmp_cfg
try:
    settings = Settings()
    assert settings.wake_word_enabled is True
    assert settings.wake_word == "jarvis"
    settings.ack_sound_path = sound_path
    settings.save()
    loaded = Settings.load()
    assert loaded.ack_sound_path == sound_path
    assert loaded.wake_word_enabled is True
finally:
    settings_mod.config_path = _orig_config_path

print("WAKE WORD + ORB + SOUND TEST OK")
