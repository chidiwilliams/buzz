"""Manual test: capture real system audio through buzz.system_audio.

Plays a test tone file through the default output device and checks that the
loopback source delivers 16 kHz mono float32 with the right timeline.

    python tests/manual/system_audio_probe.py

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

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from buzz import system_audio  # noqa: E402

SR = 48000
EXPECTED_SR = system_audio.SYSTEM_AUDIO_SAMPLE_RATE
failures = []


def check(name, ok, detail=""):
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f" — {detail}" if detail else ""))
    if not ok:
        failures.append(name)


def write_test_wav(path):
    """1.5s 440 Hz, 2.0s silence, 1.5s 880 Hz at 48 kHz mono."""
    tone1 = 0.5 * np.sin(2 * np.pi * 440 * np.arange(int(1.5 * SR)) / SR)
    gap = np.zeros(int(2.0 * SR))
    tone2 = 0.5 * np.sin(2 * np.pi * 880 * np.arange(int(1.5 * SR)) / SR)
    signal = np.concatenate([tone1, gap, tone2]).astype(np.float32)
    with wave.open(path, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(SR)
        wf.writeframes((signal * 32767).astype(np.int16).tobytes())


def peak_freq(block, rate):
    spectrum = np.abs(np.fft.rfft(block * np.hanning(block.size)))
    return float(np.fft.rfftfreq(block.size, 1 / rate)[int(np.argmax(spectrum))])


def main():
    print("1. enumerate loopback devices")
    check("system_audio.is_available()", system_audio.is_available())
    devices = system_audio.system_audio_devices()
    print(f"     devices: {devices}")
    check("at least one loopback device", len(devices) > 0, f"{len(devices)} found")
    if not devices:
        return 1
    device_index = devices[0][0]
    info = system_audio.get_device_info(device_index)
    print(f"     info: {info}")
    check("index is in the system audio space",
          system_audio.is_system_audio_device(device_index))
    check("is_default resolved", any(
        system_audio.get_device_info(i)["is_default"] for i, _ in devices
    ))

    wav_path = os.path.join(tempfile.gettempdir(), "buzz_system_audio_test.wav")
    write_test_wav(wav_path)

    print("\n2. capture while playing a tone pattern")
    received = []
    first_block_at = []
    lock = threading.Lock()

    def callback(in_data, frame_count, time_info, status):
        with lock:
            if not first_block_at:
                first_block_at.append(time.perf_counter())
            received.append(in_data.ravel().copy())

    stream = system_audio.SystemAudioStream(
        device=device_index, samplerate=EXPECTED_SR, channels=1, callback=callback
    )
    check("stream.samplerate == 16000", stream.samplerate == EXPECTED_SR,
          str(stream.samplerate))
    started = time.perf_counter()
    with stream:
        time.sleep(0.3)
        play_started = time.perf_counter()
        subprocess.run(
            [sys.executable, "-c",
             f"import winsound; winsound.PlaySound(r'{wav_path}', "
             f"winsound.SND_FILENAME)"],
            check=True,
        )
        play_seconds = time.perf_counter() - play_started
        time.sleep(0.8)
        stop_at = time.perf_counter()
    wall = time.perf_counter() - started

    with lock:
        audio = np.concatenate(received) if received else np.zeros(0, dtype=np.float32)
    audio_seconds = audio.size / EXPECTED_SR
    streaming_seconds = (stop_at - first_block_at[0]) if first_block_at else 0.0
    print(f"     playback {play_seconds:.2f}s | captured {audio_seconds:.2f}s "
          f"({audio.size} samples) | streaming window {streaming_seconds:.2f}s "
          f"| total {wall:.2f}s wall clock (startup {first_block_at[0] - started:.2f}s)")

    check("audio delivered", audio.size > 0)
    check("dtype is float32", audio.dtype == np.float32, str(audio.dtype))
    # Compare against the window in which the stream was delivering blocks, not
    # against the process start: opening the endpoint takes a fraction of a second.
    check("captured length tracks wall clock",
          abs(audio_seconds - streaming_seconds) < 0.25,
          f"delta {audio_seconds - streaming_seconds:+.3f}s")

    window = int(0.1 * EXPECTED_SR)
    rms = np.array([
        float(np.sqrt(np.mean(audio[i * window:(i + 1) * window] ** 2)))
        for i in range(audio.size // window)
    ])
    # Relative threshold: the system volume is whatever the user left it at.
    loud = rms > 0.25 * rms.max() if rms.size and rms.max() > 0 else np.zeros(0, bool)
    print(f"     loudest 100 ms window: {rms.max() if rms.size else 0:.4f} rms "
          f"(volume independent check below)")
    runs, start = [], None
    for i, value in enumerate(loud):
        if value and start is None:
            start = i
        elif not value and start is not None:
            runs.append((start, i))
            start = None
    if start is not None:
        runs.append((start, len(loud)))

    runs = [(a, b) for a, b in runs if (b - a) >= 5]  # ignore clicks
    print("     loud runs: " +
          ", ".join(f"{a * 0.1:.1f}-{b * 0.1:.1f}s {peak_freq(audio[a*window:b*window], EXPECTED_SR):.0f}Hz"
                    for a, b in runs))
    check("two tones captured", len(runs) == 2, f"{len(runs)} runs")

    if len(runs) == 2:
        first, second = runs
        gap = (second[0] - first[1]) * 0.1
        check("first tone is 440 Hz",
              abs(peak_freq(audio[first[0]*window:first[1]*window], EXPECTED_SR) - 440) < 15)
        check("second tone is 880 Hz",
              abs(peak_freq(audio[second[0]*window:second[1]*window], EXPECTED_SR) - 880) < 15)
        # A dropped-silence implementation would collapse this gap to ~0.
        check("2s silence between tones preserved", 1.5 < gap < 2.5, f"{gap:.1f}s")

    print("\n3. idle endpoint keeps the timeline")
    idle_chunks = []
    idle_first = []

    def idle_cb(in_data, frame_count, time_info, status):
        if not idle_first:
            idle_first.append(time.perf_counter())
        idle_chunks.append(in_data.ravel().copy())

    idle = system_audio.SystemAudioStream(
        device=device_index, samplerate=EXPECTED_SR, channels=1, callback=idle_cb
    )
    started = time.perf_counter()
    with idle:
        time.sleep(3.0)
        idle_stop = time.perf_counter()
    idle_wall = (idle_stop - idle_first[0]) if idle_first else 0.0
    idle_audio = sum(c.size for c in idle_chunks) / EXPECTED_SR
    print(f"     idle streaming window {idle_wall:.2f}s -> {idle_audio:.2f}s audio "
          f"(startup {idle_first[0] - started:.2f}s)")
    check("idle capture keeps pace with wall clock", abs(idle_audio - idle_wall) < 0.25,
          f"delta {idle_audio - idle_wall:+.3f}s")

    print()
    if failures:
        print(f"FAILED: {len(failures)} check(s): {failures}")
        return 1
    print("ALL CHECKS PASSED")
    return 0


if __name__ == "__main__":
    sys.exit(main())
