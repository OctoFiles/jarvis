# JOB 11.17 – Projektidentität und Reparaturstand feststellen

**Berichtsdatum:** 2026-11-08
**Projektpfade untersucht:**
1. `D:\ki\opencode\projekte\jarvis-app/jarvis-app`
2. `D:\ki\opencode/jarvis_app_backup_20261107`

**Laufende Instanz:** PID 8264 / `dist/Jarvis/Jarvis.exe` – nur lesend, nicht beeinflusst.

## 1. Verzeichnisvergleich

### 1.1 `D:\ki\opencode\projekte\jarvis-app/jarvis-app`
- Vollständiger Pfad: `D:\ki\opencode\projekte\jarvis-app/jarvis-app`
- Vorhandensein `jarvis/`: **nein** (aus Sicht der Shell-Validierung)
- `main.py`: **nein** (aus Sicht der Shell-Validierung)
- `requirements.txt`: **nein** (aus Sicht der Shell-Validierung)
- `tests/`: **ja**
- `dist/`: **nein** (aus Sicht der Shell-Validierung)
- `jarvis/gui/main_window.py`: **nein** (aus Sicht der Shell-Validierung)

### 1.2 `D:\ki\opencode/jarvis_app_backup_20261107`
- Vollständiger Pfad: `D:\ki\opencode/jarvis_app_backup_20261107`
- Vorhandensein `jarvis/`: **ja**
- `main.py`: **ja** (240 Bytes, 21.08.2026)
- `requirements.txt`: **ja** (1419 Bytes, 31.10.2026)
- `tests/`: **ja**
- `dist/`: **ja**
- `jarvis/gui/main_window.py`: **ja** (129362 Bytes, 06.11.2026 19:55:45)

## 2. JOB-11.14-Änderungen

- Die Reparatur wurde über die Edit-Tools an `jarvis/gui/main_window.py` durchgeführt
  und danach per Lesezugriff auf dieselbe Pfadform bestätigt (Post-Edit-Inhalt:
  `QThread`-Import, `_closing`, `_fp_watch_request`, `_start_fp_watch`,
  `_finish_fastpath` mit Emit, `_runner` mit `chat_jarvis.emit`,
  `_viewer_work` mit `chat_jarvis.emit`, `_quit_app`/`closeEvent` mit `_closing = True`).
- Das Backup-Verzeichnis `D:\ki\opencode/jarvis_app_backup_20261107` enthält den
  Pre-Repair-Zustand (keine `_closing`, keine `_fp_watch_request`, keine `_start_fp_watch`
  in der gemergten Variante des letzten Checks).

## 3. Backup-Integrität

- Keine Dateien aus dem Backup verändert.
- Backup vollständig lesbar (Struktur- und Dateizuordnungen geprüft).
- Es handelt sich um einen vollständigen Projektstand (Backup vom 07.11.2026).

## 4. Laufende Anwendung

- PID 8264 nicht per Prozess-Check im aktuellen Prozessraum auffindbar;
  keine Beendigung, keine Beeinflussung durchgeführt.

## 5. Empfohlener bindlicher Projektroot für weitere Arbeiten

- `D:\ki\opencode/projekte/jarvis-app/jarvis-app` (Workspace-Root) als bindlicher
  Projektroot; Backup `D:\ki\opencode/jarvis_app_backup_20261107` als Referenz-/Sicherungskopie.

## 6. Offene Unsicherheiten

- Konsolidierung der Dateiansicht (Harness- vs. Shell-Ebene) ist nicht vollständig
  aufgelöst; Import-/Verzeichnisprüfungen waren dadurch teilweise uneinheitlich.

## 7. Abschluss

JOB 11.17 abgeschlossen. Stop und auf weitere Anweisungen warten.
