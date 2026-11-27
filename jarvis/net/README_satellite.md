# Jarvis-Satellit: Laptop als Remote-Mikrofon und -Lautsprecher

Der Haupt-PC bleibt die Rechenzentrale: **Whisper (STT), LLM, Tools und
TTS-Synthese** laufen ausschliesslich dort. Der Laptop ist nur noch
Ein-/Ausgabestation und braucht weder PySide6 noch ein Sprachmodell.

```
Laptop-Mikrofon ──WAV/WebSocket──▶ Haupt-PC
                                    ├─ faster-whisper (STT)
                                    ├─ LM Studio (Token-Streaming)
                                    ├─ Tool-System
                                    └─ Piper/SAPI (TTS)
Laptop-Lautsprecher ◀─Text-Chunks + WAV-WAV──┘
```

## 1. Haupt-PC: Server aktivieren

In `JarvisData/data/config.json` (bzw. `%APPDATA%\Jarvis\data\config.json`):

```json
{
  "satellite_enabled": true,
  "satellite_host": "0.0.0.0",
  "satellite_port": 8542,
  "satellite_token": "geheim",
  "satellite_tts": true,
  "satellite_suppress_local_tts": true
}
```

- `satellite_token`: leer = keine Anmeldung. **Nur im privaten Netz** leer lassen.
- `satellite_suppress_local_tts`: kein doppeltes Vorlesen auf dem Haupt-PC,
  wenn die Antwort von einem Laptop angefordert wurde.

> Hinweis: Änderungen an `satellite_enabled`/Port/Token greifen erst nach einem
> **Neustart von Jarvis** (der Server startet mit der App). Die Performance-
> Schalter (`stream_enabled`, `tts_stream`, `tool_filter_enabled`) greifen sofort.

Alternativ ohne Config-Aenderung:

```bat
run_jarvis.bat --satellite
:: oder
venv\Scripts\python.exe main.py --satellite
```

Server-Abhaengigkeiten auf dem Haupt-PC (einmalig):

```bat
venv\Scripts\python.exe -m pip install fastapi uvicorn websockets
```

Prüfen: `http://<HAUPT-PC-IP>:8542/health` muss `{"ok": true, ...}` liefern.
Die Windows-Firewall muss den Port **8542** (TCP, eingehend) erlauben.

## 2. Laptop: Client installieren und starten

Auf dem Laptop (Python 3.10+):

```bat
pip install websockets sounddevice numpy
```

Dann entweder direkt:

```bat
python satellite_client.py --host 192.168.1.50 --port 8542 --token geheim
```

oder aus dem Projektordner:

```bat
run_satellite_client.bat 192.168.1.50 geheim
```

`satellite_client.py` liegt unter `jarvis/net/client/` und ist eigenstaendig –
es kann allein auf den Laptop kopiert werden.

## 3. Bedienung

| Eingabe | Aktion |
|---|---|
| **Enter** (leer) | Aufnahme starten / stoppen (Stille beendet automatisch) |
| `Text` + Enter | Textbefehl an Jarvis senden |
| `/rec` | Aufnahme umschalten |
| `/cancel` | Laufende Antwort abbrechen |
| `/quit` | Beenden |
| `j` / `n` | Riskante Tool-Aktion bestätigen bzw. ablehnen |

Die Antwort erscheint **tokenweise** als Text; fertige Sätze werden bereits
während der Generierung als Audio gesendet und auf dem Laptop abgespielt.

## 4. Protokoll (WebSocket `/ws`)

Client → Server:

```json
{"type": "text",  "text": "Öffne Chrome"}
{"type": "audio", "format": "wav", "data": "<base64>"}
{"type": "cancel"}
{"type": "confirm_result", "key": "...", "approve": true}
{"type": "ping"}
```

Server → Client:

```json
{"type": "ready", "model": "..."}
{"type": "transcript", "text": "..."}
{"type": "chunk", "text": "Ich "}
{"type": "answer", "text": "Ich habe Chrome geöffnet."}
{"type": "tts", "format": "wav", "data": "<base64>"}
{"type": "confirm", "key": "...", "title": "...", "text": "..."}
{"type": "tool", "name": "open_app", "ok": true}
{"type": "error", "text": "..."}
```

Audio wird als 16-bit-PCM-WAV übertragen (Eingang: 16 kHz mono, Ausgang:
Samplerate aus dem WAV-Header).

## 5. Fehlerbehebung

| Problem | Lösung |
|---|---|
| `Verbindung fehlgeschlagen` | IP/Port prüfen, Firewall-Regel für 8542 anlegen, Jarvis mit `--satellite` starten |
| `Token ungueltig` | `satellite_token` in config.json und `--token` müssen identisch sein |
| Kein Ton am Laptop | `pip install sounddevice numpy`; Audioausgabegerät in Windows prüfen |
| Keine Antwort | LM Studio läuft/lädt Modell? `http://<PC>:1234/v1/models` prüfen |
| Doppelte Stimme | `satellite_suppress_local_tts: true` setzen |
