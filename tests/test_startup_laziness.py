"""Regressionstest fuer den schlanken Startpfad.

Prueft in einem frischen Prozess, dass der Import des Hauptfensters keine
teuren, fuer den Fensterstart unnoetigen Module mehr nachzieht:

  * httpx (HTTP/2, SSL-Kontext) - wird erst beim ersten Request gebraucht
  * pycaw/comtypes (Windows-Core-Audio) - nur fuer Focus Mode/Volume
  * jarvis.gui.settings_dialog - erst beim Oeffnen der Einstellungen
  * jarvis.tts.kokoro_tts - nur wenn die Kokoro-Stimme aktiv ist

Zusaetzlich: der HTTP-Client des LLM-Clients wird lazy gebaut, und
_lazy_func importiert das Zielmodul erst beim Aufruf.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

PROBE = r"""
import json, os, sys
sys.path.insert(0, os.getcwd())
import jarvis.gui.main_window  # noqa: F401
print("LAZY:" + json.dumps({
    "httpx": "httpx" in sys.modules,
    "pycaw": "pycaw" in sys.modules,
    "comtypes": "comtypes" in sys.modules,
    "settings_dialog": "jarvis.gui.settings_dialog" in sys.modules,
    "kokoro": "jarvis.tts.kokoro_tts" in sys.modules,
    "registry": "jarvis.tools.registry" in sys.modules,
}))
"""


def main() -> int:
    env = os.environ.copy()
    env["QT_QPA_PLATFORM"] = "offscreen"
    env["JARVIS_NO_CONFIG_WRITE"] = "1"
    env["JARVIS_ROOT"] = tempfile.mkdtemp(prefix="jarvis_lazy_")

    cp = subprocess.run(
        [sys.executable, "-c", PROBE],
        cwd=str(ROOT), env=env, capture_output=True, text=True,
        encoding="utf-8", errors="replace", timeout=180,
    )
    line = next((ln for ln in cp.stdout.splitlines() if ln.startswith("LAZY:")), "")
    assert cp.returncode == 0 and line, (cp.stdout[-2000:], cp.stderr[-2000:])
    state = json.loads(line[len("LAZY:"):])

    assert state["settings_dialog"] is False, "SettingsDialog wird beim Start geladen"
    assert state["kokoro"] is False, "KokoroTTS-Modul wird beim Start geladen"
    assert state["pycaw"] is False, "pycaw wird beim Start geladen"
    assert state["comtypes"] is False, "comtypes wird beim Start geladen"
    assert state["httpx"] is False, "httpx wird beim Start geladen"
    assert state["registry"] is True, "Registry fehlt im Startpfad"

    # Lazy-Werkzeug: Modul darf erst beim Aufruf importiert werden.
    from jarvis.tools.registry import _lazy_func

    sys.modules.pop("jarvis.tools.focus_mode", None)
    fn = _lazy_func("jarvis.tools.focus_mode", "set_focus_mode")
    assert callable(fn)
    assert "jarvis.tools.focus_mode" not in sys.modules, \
        "_lazy_func importiert das Modul schon beim Erzeugen"

    # HTTP-Client wird erst beim ersten Request gebaut.
    from jarvis.ai.lm_studio_client import LMStudioClient

    client = LMStudioClient("http://127.0.0.1:1/v1", "test")
    assert client._client is None, "httpx-Client wird schon im Konstruktor gebaut"
    client.close()  # darf ohne Client gefahrlos sein

    print("STARTUP LAZINESS TESTS OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
