# -*- mode: python ; coding: utf-8 -*-
import os
from importlib.util import find_spec

from PyInstaller.utils.hooks import collect_all, collect_submodules, copy_metadata

datas = []
binaries = []
hiddenimports = ['pycaw', 'comtypes', 'piper', 'faster_whisper', 'ctranslate2', 'onnxruntime', 'soundfile', 'PySide6.QtMultimedia', 'kokoro_onnx', 'phonemizer', 'pyautogui', 'h2', 'gkeepapi', 'gpsoauth']
# Eigene Module komplett einpacken: einige werden erst zur Laufzeit per
# importlib geladen (jarvis.gui.plasma.*, jarvis.gui.*) und sind fuer die
# statische Analyse unsichtbar - sonst fehlen sie in der EXE.
hiddenimports += collect_submodules('jarvis')

# Google Keep (gkeepapi/gpsoauth) liest seine Version ueber importlib.metadata -
# ohne die dist-info im Paket scheitert der Import in der EXE mit
# "No package metadata was found for gpsoauth".
for _pkg in ('gkeepapi', 'gpsoauth', 'future', 'requests'):
    try:
        datas += copy_metadata(_pkg)
    except Exception:
        pass

# Icon fuer Tray und Fenster mitliefern (project_root() zeigt beim Build auf
# den _internal-Ordner).
datas += [('jarvis.ico', '.')]

# Statische Dateien der Web-Bridge (Handy-Seite). web_bridge.py liest sie aus
# dem Ordner neben sich (STATIC_DIR) - ohne diese Daten antwortet die EXE auf
# "/" mit 404, waehrend /api/health weiter funktioniert.
# TTS-Hilfsskript fuer die Handy-Sprachausgabe: web_bridge laedt es als Datei
# neben sich (jarvis/tts/_web_synth.py). Fehlte es im Paket, blieb die Stimme
# im Browser stumm (Log: "Web-TTS-Hilfsskript fehlt").
_web_synth = os.path.join('jarvis', 'tts', '_web_synth.py')
if os.path.isfile(_web_synth):
    datas.append((_web_synth, os.path.join('jarvis', 'tts')))

# Mitwandernde Zugangs-Sicherung (Google-Login, LLM-API-Key) mit einpacken,
# damit ein Umzug auf einen anderen PC ohne neue Anmeldung funktioniert. Die
# Dateien sind gitignoriert (enthalten Tokens) und fehlen in einem frischen
# Clone einfach.
for _backup_name in ('secrets_backup.json', 'config_backup.json'):
    _backup_src = os.path.join('jarvis', _backup_name)
    if os.path.isfile(_backup_src):
        datas.append((_backup_src, 'jarvis'))

_web_static = os.path.join('jarvis', 'bridge', 'static')
if os.path.isdir(_web_static):
    for _f in os.listdir(_web_static):
        _src = os.path.join(_web_static, _f)
        if os.path.isfile(_src):
            datas.append((_src, _web_static))

# CUDA-Bibliotheken (cuBLAS/cuDNN) fuer Whisper auf der GPU mitliefern.
# ctranslate2 findet sie in der EXE sonst nicht und faellt auf die CPU zurueck.
_nvidia = find_spec('nvidia')
_nvidia_paths = list(_nvidia.submodule_search_locations or []) if _nvidia else []
if _nvidia_paths:
    _nvidia_root = _nvidia_paths[0]
    for _pkg in ('cublas', 'cudnn', 'cuda_nvrtc'):
        _bin = os.path.join(_nvidia_root, _pkg, 'bin')
        if not os.path.isdir(_bin):
            continue
        for _dll in os.listdir(_bin):
            if _dll.lower().endswith('.dll'):
                binaries.append((os.path.join(_bin, _dll),
                                 os.path.join('nvidia', _pkg, 'bin')))
tmp_ret = collect_all('faster_whisper')
datas += tmp_ret[0]; binaries += tmp_ret[1]; hiddenimports += tmp_ret[2]
tmp_ret = collect_all('ctranslate2')
datas += tmp_ret[0]; binaries += tmp_ret[1]; hiddenimports += tmp_ret[2]
tmp_ret = collect_all('piper')
datas += tmp_ret[0]; binaries += tmp_ret[1]; hiddenimports += tmp_ret[2]
tmp_ret = collect_all('pycaw')
datas += tmp_ret[0]; binaries += tmp_ret[1]; hiddenimports += tmp_ret[2]
tmp_ret = collect_all('comtypes')
datas += tmp_ret[0]; binaries += tmp_ret[1]; hiddenimports += tmp_ret[2]
# openWakeWord laedt seine ONNX-Modelle zur Laufzeit nach. Ohne sie
# scheitert der Wake-Word-Standby in der fertigen EXE, sobald kein
# Internet verfuegbar ist - deshalb mit einpacken.
tmp_ret = collect_all('openwakeword')
datas += tmp_ret[0]; binaries += tmp_ret[1]; hiddenimports += tmp_ret[2]
# Kokoro-TTS phonemisiert mit espeak-ng. Die Bibliothek und ihre Daten muessen
# mit in die EXE, sonst schlaegt die Stimmausgabe fehl (Fallback: Piper).
tmp_ret = collect_all('espeakng_loader')
datas += tmp_ret[0]; binaries += tmp_ret[1]; hiddenimports += tmp_ret[2]
# ffmpeg fuer Edge TTS und die Tonhoehen-Anpassung mitliefern.
tmp_ret = collect_all('imageio_ffmpeg')
datas += tmp_ret[0]; binaries += tmp_ret[1]; hiddenimports += tmp_ret[2]


a = Analysis(
    ['main.py'],
    pathex=[],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='Jarvis',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon='jarvis.ico',
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name='Jarvis',
)
