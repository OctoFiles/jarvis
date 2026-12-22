"""Standalone TTS-Synthese fuer die Web-Bridge.

Wird in einem EIGENEN Subprozess gestartet, damit ein Absturz der nativen
TTS-Bibliothek (Piper/ONNX oder Windows-SAPI) den Jarvis-Hauptprozess nicht
beendet. Erwartet als Argumente:
    argv[1] = Pfad zu einer .txt mit dem zu sprechenden Text
    argv[2] = Ausgabe-WAV-Pfad
    argv[3] = Piper model_dir
    argv[4] = Piper voice_name
    argv[5] = Edge-Stimme (optional)
    argv[6] = Engine (optional: edge/kokoro/piper/sapi)
    argv[7] = Kokoro model_dir (optional)
    argv[8] = Kokoro voice_name (optional)
    argv[9] = Tonhoehe in Halbtoenen (optional)
    argv[10] = Waerme 0..100 (optional)
    argv[11] = Tempo in Woertern/Minute (optional, Standard 185)
Exit-Code 0 = Erfolg, sonst Fehler.
"""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)


def main() -> int:
    if len(sys.argv) < 5:
        sys.stderr.write("usage: _web_synth.py <text.txt> <out.wav> <model_dir> <voice> [edge_voice] [engine] [kokoro_dir] [kokoro_voice]\n")
        return 4
    txt_path, out_path, model_dir, voice = sys.argv[1], sys.argv[2], sys.argv[3], sys.argv[4]
    edge_voice = sys.argv[5] if len(sys.argv) > 5 else ""
    engine = (sys.argv[6] or "edge").lower() if len(sys.argv) > 6 else "edge"
    kokoro_dir = sys.argv[7] if len(sys.argv) > 7 else ""
    kokoro_voice = sys.argv[8] if len(sys.argv) > 8 else "martin"
    try:
        pitch = int(float(sys.argv[9])) if len(sys.argv) > 9 else 0
    except (TypeError, ValueError):
        pitch = 0
    try:
        warmth = int(float(sys.argv[10])) if len(sys.argv) > 10 else 0
    except (TypeError, ValueError):
        warmth = 0
    try:
        rate = int(float(sys.argv[11])) if len(sys.argv) > 11 else 185
    except (TypeError, ValueError):
        rate = 185
    rate = max(120, min(260, rate))

    try:
        with open(txt_path, "r", encoding="utf-8") as fh:
            text = fh.read()
    except Exception as exc:
        sys.stderr.write("Text lesen fehlgeschlagen: %s\n" % exc)
        return 4

    def try_piper() -> bool:
        try:
            from jarvis.tts.piper_voice import PiperTTS

            piper = PiperTTS(model_dir, voice, allow_downloads=False)
            if piper.ensure_loaded():
                if piper.synthesize_to_wav(text, out_path):
                    return True
        except Exception as exc:
            sys.stderr.write("Piper fehlgeschlagen: %s\n" % exc)
        return False

    def try_kokoro() -> bool:
        if not kokoro_dir:
            return False
        try:
            from jarvis.tts.kokoro_tts import KokoroTTS

            kokoro = KokoroTTS(kokoro_dir, kokoro_voice, allow_downloads=False)
            if kokoro.synthesize_to_wav(text, out_path):
                return True
        except Exception as exc:
            sys.stderr.write("Kokoro fehlgeschlagen: %s\n" % exc)
        return False

    def try_edge() -> bool:
        if not edge_voice:
            return False
        try:
            from jarvis.tts.edge_tts import EdgeTTS

            if EdgeTTS(edge_voice).synthesize_to_wav(text, out_path, rate=rate):
                return True
        except Exception as exc:
            sys.stderr.write("Edge TTS fehlgeschlagen: %s\n" % exc)
        return False

    def try_sapi() -> bool:
        # Linux: erst die System-Stimme als eigener Prozess (wie in engine.py),
        # danach pyttsx3 - so klappt der Fallback auch ohne pyttsx3.
        if not sys.platform.startswith("win"):
            import shutil
            import subprocess

            exe = shutil.which("espeak-ng") or shutil.which("espeak")
            if exe:
                try:
                    subprocess.run(
                        [exe, "-v", "de", "-s", "185", "-a", "90",
                         "-w", out_path, text],
                        check=True, timeout=60, capture_output=True,
                    )
                    if os.path.isfile(out_path) and os.path.getsize(out_path) > 100:
                        return True
                except Exception as exc:
                    sys.stderr.write("espeak-ng fehlgeschlagen: %s\n" % exc)
        try:
            import pythoncom

            try:
                pythoncom.CoInitialize()
            except Exception:
                pass
        except Exception:
            pass
        try:
            import pyttsx3

            sapi = pyttsx3.init()
            try:
                sapi.setProperty("rate", 185)
            except Exception:
                pass
            sapi.save_to_file(text, out_path)
            sapi.runAndWait()
            try:
                sapi.stop()
            except Exception:
                pass
            return os.path.isfile(out_path) and os.path.getsize(out_path) > 100
        except Exception as exc:
            sys.stderr.write("SAPI fehlgeschlagen: %s\n" % exc)
            return False

    # Reihenfolge nach gewuenschter Engine: 'piper' = Piper zuerst (offline),
    # 'kokoro' = Kokoro zuerst (offline), 'sapi' = nur Windows-Stimme,
    # sonst ('edge') = Edge zuerst (am natuerlichsten).
    if engine == "sapi":
        code = 0 if try_sapi() else 2
    elif engine == "piper":
        if try_piper():
            code = 0
        else:
            code = 0 if (try_edge() or try_sapi()) else 2
    elif engine == "kokoro":
        if try_kokoro():
            code = 0
        else:
            code = 0 if (try_piper() or try_sapi()) else 2
    elif try_edge():
        code = 0
    else:
        code = 0 if (try_piper() or try_sapi()) else 2

    if code == 0 and (pitch or warmth):
        from jarvis.tts.ffmpeg_util import process_audio

        process_audio(out_path, out_path, semitones=pitch, warmth=warmth)
    return code


if __name__ == "__main__":
    sys.exit(main())
