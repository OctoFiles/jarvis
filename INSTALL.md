# Jarvis installieren – einfache Anleitung

Jarvis ist ein lokaler KI-Assistent für Windows und Linux. Er steuert den PC
per Sprache und Text. Standardmäßig läuft alles auf deinem eigenen Rechner.
Ein API-Key ist **nicht** enthalten.

Du brauchst:

- Windows 10/11 (64 Bit) **oder** Linux (Fedora/Nobara, Arch/CachyOS, Debian/Ubuntu)
- ca. 5 GB freien Speicherplatz
- Internet beim ersten Start (für Modelle und Stimmen)
- ein Sprachmodell: **LM Studio** (kostenlos) oder einen eigenen Cloud-API-Key

---

## Windows: fertige App (ohne Python)

### 1. Herunterladen

1. Öffne <https://github.com/OctoFiles/jarvis/releases>.
2. Nimm das **neueste Release**.
3. Lade unter **Assets** die Datei **`Jarvis-v…-windows-x64.zip`** herunter.
   (Nicht „Source code“ nehmen – das ist nur der Quellcode.)

### 2. Entpacken

1. Rechtsklick auf die ZIP-Datei → **Alle extrahieren …**
2. Ziel z. B. `C:\Jarvis` (kurzer Pfad, nicht in OneDrive).
3. In dem Ordner müssen zusammen liegen:
   `Jarvis.exe`, `jarvis-backend.exe` und der Ordner `_internal`.

### 3. Starten

1. Doppelklick auf `Jarvis.exe`.
2. Meldet Windows (SmartScreen) „Windows hat den Start dieser App verhindert“:
   **Weitere Informationen → Trotzdem ausführen**. Die App ist nicht signiert.
3. Beim ersten Start dauert es 10–60 Sekunden. Danach erscheint das Fenster.
   Neben der EXE wird der Ordner `JarvisData` angelegt (Einstellungen, Logs, Modelle).

### 4. Sprachmodell einrichten (LM Studio)

Ohne Modell antwortet Jarvis nicht.

1. Lade LM Studio von <https://lmstudio.ai> herunter und installiere es.
2. Starte LM Studio und lade ein Modell, z. B. **Qwen2.5-7B-Instruct** (ca. 6 GB).
3. Öffne links **Developer → Local Server** und klicke auf **Start Server**
   (Port `1234`).
4. Jarvis findet `http://localhost:1234/v1` automatisch. Oben rechts erscheint
   ein grüner Punkt mit dem Modellnamen.

**Alternativ mit Cloud-API und eigenem Key:** Klick auf den Kern → **Einstellungen
→ Sprachmodell** → Betriebsart „Cloud/API“, API-URL, Modellname und deinen Key
eintragen → **Speichern**. Der Key bleibt lokal in `JarvisData`.

### 5. Loslegen

- Sage **„Hey Jarvis, öffne Chrome“** oder tippe unten eine Frage ein.
- Beim ersten Sprechen fragt Windows nach dem Mikrofon → **Zulassen**.
- Die erste Spracheingabe lädt einmalig das Whisper-Modell herunter.
- Die erste Ansage lädt einmalig die Stimme (Piper) herunter.

**Beispiele:** „Wie viel Speicher ist frei?“, „Welche Programme habe ich
installiert?“, „Mach einen Screenshot.“, „Öffne meinen Downloads-Ordner.“

---

## Linux: aus dem Quellcode

Getestet unter Nobara/Fedora (KDE, Wayland), CachyOS/Arch und Debian/Ubuntu.

```bash
# 1. Quellcode holen
git clone https://github.com/OctoFiles/jarvis.git
cd jarvis

# 2. Einrichten (fragt vor den Systempaketen)
chmod +x setup_linux.sh run_jarvis.sh
./setup_linux.sh

# 3. Starten
./run_jarvis.sh
```

Ohne Systempakete (schon vorhanden): `./setup_linux.sh --no-system`.

**Sprachmodell:** LM Studio (Linux-AppImage) mit Local Server auf Port `1234`
starten – oder in den Einstellungen „Cloud/API“ mit eigenem Key wählen.
Weitere Linux-Details stehen in [README_LINUX.md](README_LINUX.md).

---

## Optional: Texterkennung (OCR)

Nur nötig für „Was steht auf meinem Bildschirm?“.

- **Windows:** `winget install UB-Mannheim.TesseractOCR` (im Setup Deutsch
  `deu` anhaken)
- **Linux:** wird von `setup_linux.sh` installiert
  (`tesseract` + deutsche Sprachdaten)

---

## Optional: Handy-Steuerung

1. In Jarvis **Einstellungen → Web Enabled** aktivieren und speichern.
2. Jarvis neu starten. In der Firewall Port `8537` für private Netze erlauben.
3. Im gleichen WLAN am Handy öffnen: `https://<PC-IP>:8537`
4. **Wichtig:** In den Einstellungen ein **Web Password** setzen.

Mehr dazu steht in [README.md](README.md).

---

## Privatsphäre

- Alle Daten (Chatverlauf, Einstellungen, Logs, Modelle) liegen nur lokal in
  `JarvisData/`.
- Im Repository sind **keine** API-Keys, Tokens, Verläufe oder persönlichen
  Daten enthalten.
- `JarvisData/`, Zugangs-Sicherungen und Schlüssel sind per `.gitignore`
  ausgeschlossen.

---

## Aktualisieren und entfernen

**Aktualisieren (Windows):** Neue ZIP in einen neuen Ordner entpacken, den
alten Ordner `JarvisData` dorthin kopieren, `Jarvis.exe` starten.

**Entfernen:** Fenster schließen, dann den Programmordner samt `JarvisData`
löschen. Es bleiben keine Dienste zurück. Autostart vorher in den
Einstellungen abschalten.

---

## Wenn etwas nicht klappt

| Problem | Lösung |
|---|---|
| Fenster bleibt bei „Backend wird vorbereitet …“ | `Jarvis.exe`, `jarvis-backend.exe` und `_internal` müssen im selben Ordner liegen. Log: `JarvisData\logs\jarvis.log` |
| „LM Studio wurde nicht gefunden“ | LM Studio starten, Modell laden, Server auf Port 1234 starten |
| Keine brauchbaren Antworten | Größeres Modell nutzen, z. B. Qwen2.5-7B-Instruct |
| SmartScreen blockt dauerhaft | Rechtsklick auf die ZIP → Eigenschaften → „Zulassen“ → neu entpacken |
| Kein Mikrofon | Windows-Einstellungen → Datenschutz → Mikrofon erlauben; in Jarvis ein Gerät wählen |
| Handy-Seite lädt nicht | Web Enabled gespeichert **und** Jarvis neu gestartet? Firewall-Port 8537 prüfen |

Noch mehr Hilfe: [README.md](README.md) (Windows) und
[README_LINUX.md](README_LINUX.md) (Linux).
