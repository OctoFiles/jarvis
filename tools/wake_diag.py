"""Diagnose fuer das Wake-Word-Gate: Pegel + openWakeWord-Score pro Geraet.

Aufruf:
    venv/Scripts/python.exe tools/wake_diag.py --seconds 6 --devices 15,14

Gibt fuer jedes Geraet RMS/Peak des aufgenommenen Tons sowie den maximalen
Hotword-Score aus. Damit laesst sich unterscheiden, ob (a) kein/zu leises
Audio ankommt oder (b) das Modell trotz Audio nicht anschlaegt.
"""
from __future__ import annotations

import argparse
import os
import sys
import wave

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

SAMPLE_RATE = 16000
FRAME_SIZE = 1280


def capture(device: int, seconds: float):
    import sounddevice as sd

    for rate, channels in ((48000, 2), (44100, 2), (48000, 1), (16000, 1)):
        try:
            rec = sd.rec(
                int(rate * seconds),
                samplerate=rate,
                channels=channels,
                dtype="int16",
                device=device,
            )
            sd.wait()
            return rec, rate, channels
        except Exception as exc:  # noqa: BLE001
            last = exc
            continue
    raise RuntimeError(f"Geraet {device}: {last}")


def to_mono_16k(rec: np.ndarray, rate: int) -> np.ndarray:
    samples = np.asarray(rec, dtype=np.float32)
    if samples.ndim == 2 and samples.shape[1] > 1:
        samples = samples.mean(axis=1)
    else:
        samples = samples.reshape(-1)
    if rate == 48000:
        samples = samples[::3]
    elif rate != SAMPLE_RATE:
        target = max(1, int(round(samples.size * SAMPLE_RATE / rate)))
        samples = np.interp(
            np.linspace(0, samples.size - 1, target, dtype=np.float32),
            np.arange(samples.size, dtype=np.float32),
            samples,
        )
    return np.clip(samples, -32768, 32767).astype(np.int16)


def score(mono: np.ndarray, onnx_path: str) -> float:
    from openwakeword.model import Model

    model = Model(wakeword_models=[onnx_path], inference_framework="onnx")
    best = 0.0
    frames = 0
    for start in range(0, mono.size - FRAME_SIZE, FRAME_SIZE):
        frame = mono[start:start + FRAME_SIZE]
        scores = model.predict(frame)
        frames += 1
        if scores:
            best = max(best, max(scores.values()))
    print(f"    Frames: {frames}, Max-Score: {best:.3f}")
    return best


def save_wav(path: str, mono: np.ndarray) -> None:
    with wave.open(path, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(SAMPLE_RATE)
        wav.writeframes(mono.tobytes())


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--seconds", type=float, default=6.0)
    parser.add_argument("--devices", default="")
    args = parser.parse_args()

    import sounddevice as sd

    if not args.devices:
        print("Eingabegeraete:")
        for idx, dev in enumerate(sd.query_devices()):
            if dev.get("max_input_channels", 0) > 0:
                print(f"  [{idx}] {dev['name']}  in={dev['max_input_channels']}"
                      f"  default_rate={dev['default_samplerate']}")
        return 0

    onnx_path = os.path.join(ROOT, "JarvisData", "models", "wakeword",
                             "hey_jarvis_v0.1.onnx")
    out_dir = os.path.join(ROOT, "JarvisData", "workspace")
    os.makedirs(out_dir, exist_ok=True)

    for raw in args.devices.split(","):
        raw = raw.strip()
        if not raw:
            continue
        device = int(raw)
        print(f"Geraet {device}:")
        try:
            rec, rate, channels = capture(device, args.seconds)
        except Exception as exc:  # noqa: BLE001
            print(f"    FEHLER: {exc}")
            continue
        peak = int(np.abs(rec.astype(np.int32)).max())
        rms = float(np.sqrt(np.mean(rec.astype(np.float64) ** 2)))
        print(f"    rate={rate} ch={channels} peak={peak} rms={rms:.1f}")
        mono = to_mono_16k(rec, rate)
        wav_path = os.path.join(out_dir, f"wake_diag_{device}.wav")
        save_wav(wav_path, mono)
        print(f"    WAV: {wav_path}")
        try:
            score(mono, onnx_path)
        except Exception as exc:  # noqa: BLE001
            print(f"    Modell-FEHLER: {exc}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
