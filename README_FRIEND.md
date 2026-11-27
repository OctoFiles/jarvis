# Jarvis – So startest du es (für meinen Kumpel)

Jarvis ist ein **lokaler KI-Sprachassistent** (läuft komplett auf deinem PC, nichts geht in die Cloud).
Die `Jarvis.exe` braucht **kein Python** und keine Installation – einfach den `Jarvis`-Ordner irgendwohin
kopieren und die `Jarvis.exe` doppelklicken.

## 1. Das einzige, was DU noch brauchst: LM Studio
Jarvis selbst denkt nicht – er nutzt ein KI-Modell, das in **LM Studio** läuft.

1. LM Studio herunterladen: https://lmstudio.ai  (Windows-Installer)
2. LM Studio starten, im Tab **Search** ein deutsches/englisches Modell laden, z. B.
   `Meta Llama 3.1 8B Instruct` (GGUF, Q4).
3. Im Tab **Local Server** oben rechts auf **Start Server** klicken
   (Standard: `http://localhost:1234`). **Mehr brauchst du nicht einzustellen.**

> Solange der Server läuft, antwortet Jarvis. Server aus = Jarvis meldet "offline".

## 2. Jarvis starten
- `Jarvis.exe` doppelklicken.
- Beim **ersten Start** lädt Jarvis einmalig automatisch das Spracherkennungs-Modell
  (Whisper "small") aus dem Internet – das dauert ein paar Minuten, danach ist es lokal.
- Stimme (Piper) und Wake-Word-Erkennung ("Hey Jarvis") sind **bereits eingebaut**.

## 3. Bedienung
- **Sprechen:** unten rechts das Mikrofon-Icon, oder "Sprachsteuerung" aktivieren und "Hey Jarvis" sagen.
- **Tippen:** einfach in das Eingabefeld schreiben.
- **Einstellungen:** oben rechts der Button "⚙ Einstellungen" (Lautstärke, Stimme, Wake-Word, …).
- **Chat / Daten ausblenden:** Buttons in der Kopfzeile – dann wird der Orb groß.

## 4. Hinweise
- Alle Daten (Gedächtnis, Logs, Screenshots) liegen im Ordner `JarvisData` neben der `.exe`.
- Für die Sprachausgabe braucht Windows eine Standard-Audioausgabe.
- GPU ist optional; auf CPU läuft es etwas langsamer, funktioniert aber.

Viel Spaß! Falls "offline" steht: LM Studio öffnen und den Server starten.
