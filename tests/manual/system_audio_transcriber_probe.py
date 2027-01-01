"""Manual test: live transcription pipeline fed by system audio.

Runs the real RecordingTranscriber against the WASAPI loopback device with a
stand-in model, so the capture path, the batching loop and the 16 kHz contract
are exercised without downloading Whisper.

    python tests/manual/system_audio_transcriber_probe.py

Exit code 0 when every check passes.
"""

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

from PyQt6.QtCore import QCoreApplication, QSettings  # noqa: E402

from buzz import system_audio  # noqa: E402
from buzz.sounddevice_compat import sounddevice  # noqa: E402
from buzz.transcriber.recording_transcriber import RecordingTranscriber  # noqa: E402
from buzz.transcriber.transcriber import TranscriptionOptions  # noqa: E402

SR = 48000
failures = []


def check(name, ok, detail=""):
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f" — {detail}" if detail else ""))
    if not ok:
        failures.append(name)


def write_test_wav(path):
    tone1 = 0.5 * np.sin(2 * np.pi * 440 * np.arange(int(1.5 * SR)) / SR)
    gap = np.zeros(int(2.0 * SR))
    tone2 = 0.5 * np.sin(2 * np.pi * 880 * np.arange(int(1.5 * SR)) / SR)
    signal = np.concatenate([tone1, gap, tone2]).astype(np.float32)
    with wave.open(path, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(SR)
        wf.writeframes((signal * 32767).astype(np.int16).tobytes())


def play(path):
    subprocess.run(
        [sys.executable, "-c",
         f"import winsound; winsound.PlaySound(r'{path}', winsound.SND_FILENAME)"],
        check=True,
    )


class FakeTranscriber(RecordingTranscriber):
    """RecordingTranscriber with the model replaced by a recorder of batches."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.batches = []
        self.lock = threading.Lock()
        # 2 s batches instead of 5 s, so the test finishes quickly.
        self.n_batch_samples = int(2.0 * self.sample_rate)
        self.max_queue_size = 3 * self.n_batch_samples

    def _load_model(self):
        return object()

    def _transcribe(self, samples, model, initial_prompt):
        with self.lock:
            self.batches.append(samples.copy())
        return {"text": "batch"}


def peak_freq(block, rate):
    spectrum = np.abs(np.fft.rfft(block * np.hanning(block.size)))
    return float(np.fft.rfftfreq(block.size, 1 / rate)[int(np.argmax(spectrum))])


def main():
    # Keep QSettings away from the user's real Buzz configuration.
    settings_dir = tempfile.mkdtemp(prefix="buzz_probe_settings_")
    QSettings.setDefaultFormat(QSettings.Format.IniFormat)
    QSettings.setPath(QSettings.Format.IniFormat, QSettings.Scope.UserScope, settings_dir)
    app = QCoreApplication(["buzz-system-audio-probe", "test"])  # noqa: F841

    device_index = system_audio.system_audio_devices()[0][0]
    print(f"loopback device index: {device_index}")

    print("\n1. sample rate contract")
    sample_rate = RecordingTranscriber.get_device_sample_rate(device_index)
    check("get_device_sample_rate(system audio) == 16000", sample_rate == 16000,
          str(sample_rate))
    mic_index = next(
        d["index"] for d in sounddevice.query_devices()
        if d["max_input_channels"] > 0
        and "WASAPI" in sounddevice.query_hostapis(d["hostapi"])["name"]
    )
    check("microphone still uses the PortAudio path",
          not system_audio.is_system_audio_device(mic_index),
          f"mic index {mic_index}")

    wav_path = os.path.join(tempfile.gettempdir(), "buzz_system_audio_test.wav")
    write_test_wav(wav_path)

    print("\n2. live transcription batches")
    transcriber = FakeTranscriber(
        # 0.0 disables Buzz's silence gate so the check does not depend on the
        # machine's volume setting; production keeps the configured threshold.
        transcription_options=TranscriptionOptions(language="en", silence_threshold=0.0),
        input_device_index=device_index,
        sample_rate=sample_rate,
        model_path="unused",
        sounddevice=sounddevice,
    )
    errors = []
    transcriber.error.connect(lambda message: errors.append(message))

    thread = threading.Thread(target=transcriber.start, daemon=True)
    thread.start()
    time.sleep(1.0)

    started = time.perf_counter()
    play(wav_path)   # 1.5s 440 Hz + 2.0s silence + 1.5s 880 Hz
    play(wav_path)
    played_seconds = time.perf_counter() - started
    time.sleep(1.5)

    transcriber.stop_recording()
    thread.join(timeout=8)
    print(f"     played {played_seconds:.2f}s of audio; "
          f"{len(transcriber.batches)} batch(es) transcribed")

    check("no errors emitted", not errors, str(errors))
    check("thread finished", not thread.is_alive())
    with transcriber.lock:
        batches = list(transcriber.batches)
    check("at least 3 batches", len(batches) >= 3, f"{len(batches)} batches")
    if not batches:
        return 1

    sizes = [b.size for b in batches]
    seconds = [s / sample_rate for s in sizes]
    print(f"     batch lengths (s): {[round(s, 2) for s in seconds]}")
    check("every batch is a plausible 2 s chunk",
          all(0.4 < s < 3.5 for s in seconds), f"{[round(s, 2) for s in seconds]}")
    check("all samples are float32 1-D",
          all(b.dtype == np.float32 and b.ndim == 1 for b in batches))

    combined = np.concatenate(batches)
    total = combined.size / sample_rate
    print(f"     total transcribed audio: {total:.2f}s of {played_seconds:.2f}s played")
    # ~1.1s per play is silence, which Buzz still consumes but does not transcribe
    check("captured most of what was played", total > 0.6 * played_seconds,
          f"{total:.2f}s of {played_seconds:.2f}s")

    print("\n3. content reached the model")
    window = int(0.1 * sample_rate)
    window_rms = np.array([
        float(np.sqrt(np.mean(combined[i * window:(i + 1) * window] ** 2)))
        for i in range(combined.size // window)
    ])
    threshold = 0.25 * window_rms.max() if window_rms.size and window_rms.max() > 0 else 0.0
    freqs = []
    for i, level in enumerate(window_rms):
        if level > threshold:
            freqs.append(round(peak_freq(combined[i * window:(i + 1) * window], sample_rate)))
    print(f"     dominant frequencies in loud windows: {sorted(set(freqs))}")
    check("440 Hz captured", 440 in freqs or any(abs(f - 440) < 20 for f in freqs))
    check("880 Hz captured", 880 in freqs or any(abs(f - 880) < 20 for f in freqs))

    print()
    if failures:
        print(f"FAILED: {len(failures)} check(s): {failures}")
        return 1
    print("ALL CHECKS PASSED")
    return 0


if __name__ == "__main__":
    sys.exit(main())
