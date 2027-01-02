"""Manual end-to-end test: system audio -> Whisper text.

Plays synthesised speech through the default output device, captures it with
buzz.system_audio, and transcribes the capture with faster-whisper. Proves the
whole promise of the feature without downloading Buzz's full dependency set.

    python tests/manual/system_audio_speech_probe.py [model]

``model`` defaults to base.en (faster-whisper name, ~145 MB, downloaded once).
The system volume is raised for the duration of the capture and restored after,
so the result does not depend on how loud the machine happens to be.
"""

import ctypes
import os
import subprocess
import sys
import tempfile
import threading
import time
import wave

import numpy as np

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, REPO_ROOT)

from buzz import system_audio  # noqa: E402

SENTENCE = ("Hello, this is a test of Buzz transcribing the audio that is "
            "playing on this computer. Thank you for listening.")
MODEL = sys.argv[1] if len(sys.argv) > 1 else "base.en"
PROBE_VOLUME = 0.5
failures = []


def check(name, ok, detail=""):
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f" — {detail}" if detail else ""))
    if not ok:
        failures.append(name)


def get_volume():
    """(control, level) for the default output endpoint, or (None, None)."""
    try:
        from pycaw.pycaw import AudioUtilities
    except Exception:
        return None, None
    device = AudioUtilities.GetSpeakers()
    return device.EndpointVolume, device.EndpointVolume.GetMasterVolumeLevelScalar()


def synthesise(path: str) -> None:
    script = (
        "Add-Type -AssemblyName System.Speech; "
        "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
        "$s.Rate = 0; "
        f"$s.SetOutputToWaveFile('{path}'); "
        f"$s.Speak('{SENTENCE}'); "
        "$s.Dispose();"
    )
    subprocess.run(["powershell", "-NoProfile", "-Command", script], check=True,
                   capture_output=True)


def load_asr(model_name: str):
    """Return (transcribe_fn, label). faster-whisper first, whisper.cpp second."""
    try:
        import faster_whisper

        name = model_name[: -len(".en")] if model_name.endswith(".en") else model_name
        model = faster_whisper.WhisperModel(name, device="cpu", compute_type="int8")

        def transcribe(audio, rate):
            segments, _ = model.transcribe(audio=audio, language="en", beam_size=1,
                                           vad_filter=True, without_timestamps=True)
            return " ".join(s.text.strip() for s in segments).strip()

        return transcribe, f"faster-whisper {model_name}"
    except Exception as exc:
        print(f"  faster-whisper unavailable ({type(exc).__name__}: {exc})")

    from pywhispercpp.model import Model

    ggml_name = model_name if model_name.endswith(".bin") else f"ggml-{model_name}.bin"
    cache_dir = os.path.join(os.path.expanduser("~"), ".cache", "buzz-probe-models")
    os.makedirs(cache_dir, exist_ok=True)
    model_path = os.path.join(cache_dir, ggml_name)
    if not os.path.exists(model_path):
        url = f"https://huggingface.co/ggerganov/whisper.cpp/resolve/main/{ggml_name}"
        print(f"  downloading {url} ...")
        subprocess.run(["curl", "-L", "--fail", "-o", model_path + ".part", url], check=True)
        os.replace(model_path + ".part", model_path)
    model = Model(model_path, print_progress=False, n_threads=max(2, os.cpu_count() // 2))

    def transcribe(audio, rate):
        segments = model.transcribe(np.ascontiguousarray(audio, dtype=np.float32),
                                    language="en")
        return " ".join(segment.text.strip() for segment in segments).strip()

    return transcribe, f"whisper.cpp {ggml_name}"


def main():
    device_index = system_audio.system_audio_devices()[0][0]
    wav_path = os.path.join(tempfile.gettempdir(), "buzz_speech_probe.wav")
    synthesise(wav_path)
    with wave.open(wav_path, "rb") as wf:
        speech_seconds = wf.getnframes() / wf.getframerate()
    print(f"synthesised {speech_seconds:.2f}s of speech -> {wav_path}")

    control, original_volume = get_volume()
    if control is not None:
        print(f"system volume {original_volume:.2f} -> {PROBE_VOLUME:.2f} for the capture")
        control.SetMasterVolumeLevelScalar(PROBE_VOLUME, None)

    chunks = []
    lock = threading.Lock()

    def callback(in_data, frame_count, time_info, status):
        with lock:
            chunks.append(in_data.ravel().copy())

    stream = system_audio.SystemAudioStream(
        device=device_index, samplerate=system_audio.SYSTEM_AUDIO_SAMPLE_RATE,
        channels=1, callback=callback,
    )
    try:
        with stream:
            time.sleep(0.3)
            subprocess.run([sys.executable, "-c",
                            f"import winsound; winsound.PlaySound(r'{wav_path}', "
                            f"winsound.SND_FILENAME)"], check=True)
            time.sleep(0.7)
    finally:
        if control is not None and original_volume is not None:
            control.SetMasterVolumeLevelScalar(original_volume, None)
            print(f"system volume restored to {original_volume:.2f}")

    with lock:
        audio = np.concatenate(chunks) if chunks else np.zeros(0, dtype=np.float32)
    rate = system_audio.SYSTEM_AUDIO_SAMPLE_RATE
    print(f"captured {audio.size / rate:.2f}s at {rate} Hz, "
          f"peak {np.abs(audio).max() if audio.size else 0:.3f}")

    check("audio captured", audio.size / rate > speech_seconds * 0.9,
          f"{audio.size / rate:.2f}s of {speech_seconds:.2f}s speech")

    print("\ntranscribing (first run downloads the model)...")
    transcribe, label = load_asr(MODEL)
    print(f"  engine: {label}")
    text = transcribe(audio, rate)
    print(f"\n  transcript: {text!r}")

    lowered = text.lower()
    check("transcript is not empty", bool(text))
    check("heard 'buzz'", "buzz" in lowered)
    check("heard 'computer'", "computer" in lowered)
    check("heard 'listening' or 'listening.'", "listen" in lowered)

    # Rough word accuracy against the spoken sentence.
    spoken = [w.strip(".,").lower() for w in SENTENCE.split()]
    heard = [w.strip(".,").lower() for w in text.split()]
    matched = sum(1 for w in spoken if w in heard)
    print(f"  word match: {matched}/{len(spoken)}")

    print()
    if failures:
        print(f"FAILED: {len(failures)} check(s): {failures}")
        return 1
    print("ALL CHECKS PASSED")
    return 0


if __name__ == "__main__":
    ctypes.windll.ole32.CoInitializeEx(None, 0)  # pycaw/COM
    sys.exit(main())
