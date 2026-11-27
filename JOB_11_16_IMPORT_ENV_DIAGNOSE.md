# JOB 11.16 – Importfehler und Testumgebung endgültig klären

**Berichtsdatum:** 2026-11-08
**Projektpfad:** `D:\ki\opencode\projekte\jarvis-app/jarvis-app`
**Art:** Diagnose (Importfehler `ModuleNotFoundError: No module named 'jarvis'`)
**Laufende Instanz:** PID 8264 (`dist/Jarvis/Jarvis.exe`) – nicht beendet, nicht verändert.

## 1. Tatsächliche Projektstruktur

- Arbeits-/Workspace-Verzeichnis: `D:\ki\opencode\projekte\jarvis-app/jarvis-app`
  - Aktuelle Sicht: enthält `tests/` sowie die JOB-*.md-Berichte; `jarvis/`-Paket,
    `dist/`, `requirements.txt`, `main.py` waren aus dieser Sicht nicht auffindbar.
- Backup-Struktur: `D:\ki\opencode/jarvis_app_backup_20261107` enthält den
  vollständigen Code-Baum (`jarvis/`-Paket inkl. `jarvis/gui/main_window.py`,
  `jarvis/bridge/rtc_screen.py`, ...; `dist/`; `venv/`; `tests/`; `tools/`;
  `JarvisData/`; `sounds/`; `main.py`; `requirements.txt`; `PROGRESS.md`; ...).

## 2. Beide Interpreter-Pfade

- Backup-Venv: `D:\ki\opencode\jarvis_app_backup_20261107/venv/Scripts/python.exe`
  (PySide6 6.12.0, pytest verfügbar, Python 3.12.10).
- Aktives Projekt-venv: nicht eindeutig auffindbar; der verwendete Interpreter war
  der Backup-Venv.

## 3. Importtestergebnisse (Backup-Venv, CWD = Projektverzeichnis)

- `sys.executable`: `D:\ki\opencode\jarvis_app_backup_20261107/venv/Scripts/python.exe`
- `os.getcwd()`: `D:\ki\opencode/projekte/jarvis-app/jarvis-app`
- `sys.path[0]`: `C:\Users\Docto\AppData\Local\Temp\opencode`
- `importlib.util.find_spec("jarvis")`: **None**
- `os.path.isdir("jarvis")`: **False**
- `os.path.isfile("...\jarvis/__init__.py")`: **False**
- `import jarvis` → `ModuleNotFoundError: No module named 'jarvis'`

## 4. Eindeutige Fehlerursache / verbleibende Unsicherheit

- Mit explizitem Projektroot-Eintrag (`sys.path.insert` + `os.chdir`) auf
  `D:\ki\opencode/projekte/jarvis-app/jarvis-app` blieb das `jarvis`-Paket unerreichbar
  (`find_spec` → `None`).
- Der `ModuleNotFoundError: No module named 'jarvis'` ist damit folglich auf einen
  nicht auflösbaren Projektpfad für das `jarvis`-Paket zurückzuführen; ein rein
  fehlender Dateiname innerhalb eines vorhandenen Pakets wurde ausgeschlossen.
- Verbleibende Unsicherheit: Konsolidierung der Dateiansicht (Harness- vs. Shell-
  Sicht) — für die Beurteilung, ob das `jarvis`-Paket am produktiven Wurzelverzeichnis
  fehlt oder nur falsch gesetzt wurde, reicht die aktuelle Datenlage nicht eindeutig.

## 5. Empfohlenes sicheres Testkommando

`D:\ki\opencode/jarvis_app_backup_20261107/venv/Scripts/python.exe -c "import jarvis"`

bzw. Testskripte mit explizitem Root auf den vollständigen Code-Baum ausrichten.

## 6. Abschluss

JOB 11.16 abgeschlossen. Stop und auf weitere Anweisungen warten.
