"""Kokoro-TTS: Grundfunktionen ohne Modell-Download pruefen."""
import os
import sys
import tempfile

sys.path.insert(0, ".")

from jarvis.config.settings import Settings
from jarvis.tts import kokoro_tts

assert Settings().kokoro_voice == "martin"
assert [name for name, _label in kokoro_tts.KOKORO_VOICES] == ["martin"]

with tempfile.TemporaryDirectory() as tmp:
    voice = kokoro_tts.KokoroTTS(tmp, allow_downloads=False)
    # Ohne Modell darf nichts passieren - aber auch kein Absturz.
    assert voice.files_present() is False
    assert voice.ensure_model() is False
    out = os.path.join(tmp, "out.wav")
    assert voice.synthesize_to_wav("Hallo", out) is False
    assert not os.path.exists(out)
    assert voice.is_loaded() is False

# Stimmenwechsel am geladenen Objekt (ohne echtes Modell).
with tempfile.TemporaryDirectory() as tmp:
    voice = kokoro_tts.KokoroTTS(tmp)
    voice.set_voice("martin")
    assert voice.voice_name == "martin"

print("KOKORO-TTS TEST OK")
