import os
import sys

os.environ["QT_QPA_PLATFORM"] = "offscreen"
sys.path.insert(0, ".")

from PySide6.QtWidgets import QApplication

app = QApplication(sys.argv)

from jarvis.config.settings import Settings
from jarvis.tools.registry import ToolRegistry

settings = Settings()
registry = ToolRegistry(settings)

ok, err = registry.validate("does_not_exist", {})
assert not ok, "unbekanntes Tool muss abgelehnt werden"

ok, err = registry.validate("open_app", {})
assert not ok and "name" in err, err

ok, err = registry.validate("click", {"x": "nicht-zahl", "y": 5})
assert not ok and "x" in err, err

args = {"x": "120.7", "y": 80}
ok, err = registry.validate("click", args)
assert ok and isinstance(args["x"], float), (ok, err, args)

ok, err = registry.validate("click", {"x": 10, "y": 10, "button": "oben"})
assert not ok and "button" in err, err

ok, err = registry.validate("press_key", {"keys": 123})
assert ok, err

# Tool-Anzahl waeht mit dem Projekt (war frueher 14) - hier nur pruefen,
# dass die Kern-Tools vollstaendig registriert sind.
assert len(registry.names) >= 14, registry.names
specs = registry.specs_json(full=True)
for name in ["open_app", "close_app", "open_url", "open_path", "type_text",
             "press_key", "click", "move_mouse", "scroll", "screenshot",
             "read_screen", "read_clipboard", "get_active_window", "play_music"]:
    assert name in specs, name

tool = registry.get("close_app")
assert tool.is_risky({"name": "x"}) is True
tool_path = registry.get("open_path")
assert tool_path.is_risky({"path": "C:\\evil\\run.bat"}) is True
assert tool_path.is_risky({"path": "%USERPROFILE%\\Downloads"}) is False

# --- Settings-Dialog ---
from jarvis.gui.settings_dialog import SettingsDialog

dialog = SettingsDialog(settings)
dialog.host_edit.setText("127.0.0.1")
dialog.port_spin.setValue(9999)
dialog.model_combo.setCurrentText("test-model")
dialog._on_accept()
result = dialog.result_settings
assert result.server_host == "127.0.0.1" and result.server_port == 9999
assert result.model_name == "test-model"

# --- TTS-Engine ---
from jarvis.tts.engine import TTSEngine

tts = TTSEngine(volume=0.5, rate=180)
tts.stop()
tts.shutdown()

print("REGISTRY + SETTINGS-DIALOG + TTS TEST OK")
