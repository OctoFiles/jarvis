# JOB 11.20 – Arbeitsverzeichnis und Importpfad eindeutig aufklären

**Berichtsdatum:** 2026-11-08
**Interpreter:** `D:\ki\opencode/jarvis_app_backup_20261107/venv/Scripts/python.exe`
**Verbindlicher Arbeitsroot:** `D:\ki\opencode/projekte/jarvis-app/jarvis-app`
**Backup:** `D:\ki\opencode/jarvis_app_backup_20261107`

## 1. Ausgaben des einzelnen Python-Prozesses

- `os.getcwd()` = `D:\ki\opencode\projekte\jarvis-app/jarvis-app`
- `sys.executable` = `D:\ki\opencode/jarvis_app_backup_20261107/venv/Scripts/python.exe`
- `sys.path` = `['', 'C:\\Users\\Docto\\AppData\\Local\\Programs\\Python\\Python312\\python312.zip', '...DLLs', '...Lib', '...Python312', 'D:\\ki\\opencode\\jarvis_app_backup_20261107\\venv', '...site-packages', ...]`
- `ROOT_EXISTS` = True
- `JARVIS_EXISTS` (ROOT/jarvis) = False
- `JARVIS_INIT` (ROOT/jarvis/__init__.py) = False
- `MW` (ROOT/jarvis/gui/main_window.py) = False
- `REG` (ROOT/jarvis/tools/registry.py) = False
- `ENTRIES` (ROOT) = ['JOB_11_10_THREAD_ISOLATION.md', 'JOB_11_11_BRIDGE_RTC_DIAGNOSE.md', 'JOB_11_12_BRIDGE_RTC_GUARDIAN.md', 'JOB_11_13_DXCAM_PRODUCTION_DIAGNOSE.md', 'JOB_11_8_DYNAMIC_BAR_DIAGNOSE.md', 'JOB_11_8_WRITE_PROBE.md', 'JOB_11_9_WINDOWS_QT_DIAGNOSE.md', 'tests']
- `MB_SIZE` = 129362
- `MB_SHA` = `cce361418305c0dae5e50d3f4c6f278437cbbe569d1813f05ea857fc3b4ceae7fc`
- `SPEC_ROOT` = None
- `SPEC_BACKUP` = ModuleSpec(name='jarvis', origin='D:\ki\opencode/jarvis_app_backup_20261107/jarvis/__init__.py', submodule_search_locations=['D:\ki\opencode/jarvis_app_backup_20261107/jarvis'])
- `IMPORT_BACKUP_OK` = `D:\ki\opencode/jarvis_app_backup_20261107/jarvis/__init__.py`

## 2. Tatsächlicher Speicherort des Quellpakets

- Das Quellpaket `jarvis` liegt unter: `D:\ki\opencode/jarvis_app_backup_20261107/jarvis`
- Mit dem Backup-Root auf `sys.path` gelangte `find_spec('jarvis')` und `import jarvis` erfolgreich.

## 3. Erklärung, warum JOB 11.19 den Import nicht auflösen konnte

- JOB 11.19 testete den Import direkt aus dem bindenden Arbeitsroot `D:\ki\opencode/projekte/jarvis-app/jarvis-app`.
- Dort existiert kein `jarvis`-Ordner (`JARVIS_EXISTS=False`, `JARVIS_INIT=False`, `MW=False`, `REG=False`, `SPEC_ROOT=None`).
- Der `ModuleNotFoundError: No module named 'jarvis'` ist damit eindeutig auf den nicht vorhandenen Ordner im angegebenen Arbeitsroot zurückzuführen; der tatsächliche Quellpfad liegt im Backup-Baum.

## 4. Offene Punkte

- Ob das vollständige bearbeitete Quellpaket zusätzlich außerhalb des Backups existiert, wurde nicht abschließend geklärt.

## 5. Abschluss

JOB 11.20 abgeschlossen. Stop und auf weitere Anweisungen warten.
