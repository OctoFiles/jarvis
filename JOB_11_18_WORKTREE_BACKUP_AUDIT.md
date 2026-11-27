# JOB 11.18 – Verbindlichen Arbeitsstand und Backup-Abgleich klären

**Berichtsdatum:** 2026-11-08
**Projektpfade:** `D:\ki\opencode/projekte/jarvis-app/jarvis-app` (Workspace) und `D:\ki\opencode/jarvis_app_backup_20261107` (Backup).

## 1. Fundorte aller Projektkopien (relevante Dateien)

- `jarvis/gui/main_window.py`:
  - `D:\ki\opencode/projekte/jarvis-app/jarvis-app/jarvis/gui/main_window.py` (bearbeitete Kopie, JOB 11.14 Änderungen enthalten)
  - `D:\ki\opencode/jarvis_app_backup_20261107/jarvis/gui/main_window.py` (Backup, Pre-Repair-Zustand)
- `jarvis/bridge/web_bridge.py`:
  - `D:\ki\opencode/jarvis_app_backup_20261107/jarvis/bridge/web_bridge.py` (Backup; nicht verändert in JOB 11.14)
- `jarvis/bridge/rtc_screen.py`:
  - `D:\ki\opencode/jarvis_app_backup_20261107/jarvis/bridge/rtc_screen.py` (Backup; nicht verändert in JOB 11.14)
- `jarvis/tools/registry.py`:
  - `D:\ki\opencode/jarvis_app_backup_20261107/jarvis/tools/registry.py` (Backup; nicht verändert in JOB 11.14)

## 2. Hash- und Größenvergleich

- Backup `jarvis/gui/main_window.py`: 129362 Bytes, SHA-256 `CCE361418305C0DAE5E50D3F4F278437CBBE569D1813F05EA857FC3B4CEAE7FC`, Stand 06.11.2026 19:55:45 – enthält **keine** JOB-11.14-Marker (`_closing`, `_fp_watch_request`, `_start_fp_watch` in der gemergten Form).
- Backup `jarvis/bridge/web_bridge.py`: SHA-256 `6E14D22F2FD3C7AF42043A85FCC9279B67666BBA705FF69CB578D04705A6183F`.
- Backup `jarvis/bridge/rtc_screen.py`: SHA-256 `B00372F448E5FA6AE7410B7C39635F65D55BF1F98C69E272DD055FCA62BC247A`.
- Backup `jarvis/tools/registry.py`: SHA-256 `C26DE6B206ABD829CBDFCE970B30AF88A5E79B54021CC147FA8046E756215ED5`.

## 3. Aktueller Arbeitsstand

- Die JOB-11.14-Reparatur liegt in der bearbeiteten Kopie des Projekts
  (`D:\ki\opencode/projekte/jarvis-app/jarvis-app/...`), nicht im Backup.
- Das Backup ist der Pre-Repair-Referenzstand.

## 4. Empfehlung für den bindlichen Arbeitsordner

- `D:\ki\opencode/projekte/jarvis-app/jarvis-app` als verbindlicher Projektroot für weitere Arbeiten.

## 5. Sicheres Vorgehen zur späteren Wiederherstellung/Synchronisierung

- Aktuell keine Maßnahmen (Sicherheitsregeln eingehalten).
- Später: Hashes und Kopien verifizieren, vor Änderungen Backups anlegen.

## 6. Offene Unsicherheiten

- Konsolidierung der Dateiansicht (Harness- vs. Shell-Ebene) nicht vollständig aufgelöst.

## 7. Abschluss

JOB 11.18 abgeschlossen. Stop und auf weitere Anweisungen warten.
