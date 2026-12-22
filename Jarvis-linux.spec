# -*- mode: python ; coding: utf-8 -*-
"""Linux-Build fuer Jarvis: erzeugt EINE ausfuehrbare Datei ``dist/Jarvis``.

    venv-linux/bin/pyinstaller --clean --noconfirm \
        --distpath dist-linux --workpath build/pyinstaller-linux Jarvis-linux.spec

Das Ergebnis ist eine einzelne ELF-Datei (kein Ordner zum Mitkopieren).
Qt, Piper, Whisper (CPU), openWakeWord, ffmpeg und PySide6 stecken mit drin;
beim ersten Start entpackt sich das Programm nach /tmp (dauert ein paar
Sekunden), danach startet es wie gewohnt.

CUDA (Whisper auf der GPU) wird bewusst NICHT eingepackt - die cuBLAS/cuDNN-
Wheels sind allein ~1,3 GB. Mit ``BUNDLE_CUDA=1`` laesst sich das einschalten:

    BUNDLE_CUDA=1 venv-linux/bin/pyinstaller --clean --noconfirm Jarvis-linux.spec
"""
import os

from PyInstaller.utils.hooks import collect_all, copy_metadata

BUNDLE_CUDA = os.environ.get("BUNDLE_CUDA") == "1"

datas = []
binaries = []
hiddenimports = [
    "piper",
    "faster_whisper",
    "ctranslate2",
    "onnxruntime",
    "soundfile",
    # Mikrofonaufnahme. sounddevice wird erst beim Start der Aufnahme
    # importiert (lazy) - ohne diesen Eintrag fehlt es in der Binary und
    # Jarvis meldet "Paket 'sounddevice' fehlt". cffi/_cffi_backend sind
    # seine Bindings an libportaudio (Systempaket portaudio).
    "sounddevice",
    "cffi",
    "_cffi_backend",
    "PySide6.QtMultimedia",
    "pyautogui",
    "h2",
    "gkeepapi",
    "gpsoauth",
    "openwakeword",
    "openwakeword.model",
]

# Eigene Module komplett einpacken: viele werden erst zur Laufzeit per
# importlib geladen (jarvis.gui.plasma.* ueber __getattr__, Skills, Plugins)
# und sind fuer die statische Analyse unsichtbar. Bewusst ueber das
# Dateisystem statt collect_submodules(): das importiert die Pakete und
# verliert alles, was dabei scheitert (z. B. Module mit PortAudio/PySide6).
def _jarvis_modules(pkg: str = "jarvis") -> list[str]:
    found = []
    base = os.path.join(os.getcwd(), pkg)
    for _root, _dirs, _files in os.walk(base):
        _dirs[:] = [d for d in _dirs if d != "__pycache__"]
        for _f in _files:
            if not _f.endswith(".py"):
                continue
            _rel = os.path.relpath(os.path.join(_root, _f), os.path.dirname(base))
            _mod = _rel[:-3].replace(os.sep, ".")
            if _mod.endswith(".__init__"):
                _mod = _mod[: -len(".__init__")]
            found.append(_mod)
    return sorted(found)


_jarvis_all = _jarvis_modules()
print(f"[spec] {len(_jarvis_all)} eigene Module eingepackt")
hiddenimports += _jarvis_all

# gkeepapi/gpsoauth lesen ihre Version ueber importlib.metadata - ohne die
# dist-info im Paket scheitert der Import mit "No package metadata was found".
for _pkg in ("gkeepapi", "gpsoauth", "future", "requests"):
    try:
        datas += copy_metadata(_pkg)
    except Exception:
        pass

# Fenster-/Tray-Icon (unter Linux als PNG).
for _icon in ("jarvis.png", "jarvis.ico"):
    if os.path.isfile(_icon):
        datas.append((_icon, "."))

# Statische Dateien der Web-Bridge (Handy-Seite), rekursiv - web_bridge.py
# liest sie aus dem Ordner neben sich (STATIC_DIR); ohne sie antwortet die
# Bridge auf "/" mit 404, obwohl /api/health funktioniert.
_web_static = os.path.join("jarvis", "bridge", "static")
if os.path.isdir(_web_static):
    for _root, _dirs, _files in os.walk(_web_static):
        for _f in _files:
            _src = os.path.join(_root, _f)
            datas.append((_src, _root))

# TTS-Hilfsskript fuer die Handy-Sprachausgabe (wird als Datei daneben geladen).
_web_synth = os.path.join("jarvis", "tts", "_web_synth.py")
if os.path.isfile(_web_synth):
    datas.append((_web_synth, os.path.join("jarvis", "tts")))

# Mitwandernde Zugangs-Sicherung (Google-Login, LLM-API-Key) mit einpacken,
# damit ein Umzug auf einen anderen PC ohne neue Anmeldung funktioniert. Die
# Dateien sind gitignoriert (enthalten Tokens) und fehlen in einem frischen
# Clone einfach.
for _backup_name in ("secrets_backup.json", "config_backup.json"):
    _backup_src = os.path.join("jarvis", _backup_name)
    if os.path.isfile(_backup_src):
        datas.append((_backup_src, "jarvis"))

# Optionale Pakete: fehlt eines (z. B. auf Python 3.14), wird der Build nicht
# abgebrochen - die App faellt dann zur Laufzeit auf die anderen Engines zurueck.
for _pkg in (
    "faster_whisper",
    "ctranslate2",
    "piper",
    "openwakeword",
    "imageio_ffmpeg",
    "espeakng_loader",
    "kokoro_onnx",
):
    try:
        _d, _b, _h = collect_all(_pkg)
    except Exception as _exc:  # noqa: BLE001
        print(f"[spec] collect_all({_pkg}) uebersprungen: {_exc}")
        continue
    datas += _d
    binaries += _b
    hiddenimports += _h

# CUDA-Bibliotheken (optional): ctranslate2 sucht libcublas/libcudnn im
# Bibliothekspfad; in der entpackten Einzeldatei liegt alles im Wurzelordner.
if BUNDLE_CUDA:
    import glob

    for _lib in glob.glob(
        os.path.join(
            os.path.dirname(os.path.dirname(os.__file__)),
            "site-packages", "nvidia", "*", "lib", "*.so*",
        )
    ):
        binaries.append((_lib, "."))

a = Analysis(
    ["main.py"],
    pathex=[],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        # Nicht benoetigt und sehr gross.
        "tkinter",
        "PyQt5",
        "PyQt6",
        "PySide2",
        "matplotlib",
        "pandas",
        "IPython",
        "pytest",
    ],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

# Onefile: alle Binaries und Daten landen IN der Datei (kein COLLECT).
exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="Jarvis",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    upx_exclude=[],
    console=False,
    disable_windowed_traceback=False,
)
