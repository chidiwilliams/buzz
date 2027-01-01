"""Manual test: the Live Recording UI exposes system audio and meters it.

Builds the real widgets with the offscreen Qt platform, checks that the device
list carries the loopback entry, then records a short tone and confirms the
amplitude meter reacts — the path a user takes without opening the whole app.

    python tests/manual/system_audio_ui_probe.py [screenshot_dir]

Exit code 0 when every check passes.
"""

import os
import subprocess
import sys
import tempfile
import time
import wave

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import numpy as np  # noqa: E402
from PyQt6.QtCore import QSettings, Qt  # noqa: E402
from PyQt6.QtWidgets import QApplication  # noqa: E402

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, REPO_ROOT)

from buzz import system_audio  # noqa: E402
from buzz.widgets.audio_devices_combo_box import AudioDevicesComboBox  # noqa: E402
from buzz.widgets.recording_transcriber_widget import RecordingTranscriberWidget  # noqa: E402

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


def main():
    out_dir = sys.argv[1] if len(sys.argv) > 1 else tempfile.gettempdir()
    os.makedirs(out_dir, exist_ok=True)

    settings_dir = tempfile.mkdtemp(prefix="buzz_probe_settings_")
    QSettings.setDefaultFormat(QSettings.Format.IniFormat)
    QSettings.setPath(QSettings.Format.IniFormat, QSettings.Scope.UserScope, settings_dir)

    app = QApplication(["buzz-system-audio-ui-probe", "test"])

    print("1. device combo box")
    combo = AudioDevicesComboBox()
    labels = [combo.itemText(i) for i in range(combo.count())]
    indices = [device[0] for device in combo.audio_devices]
    for label, index in zip(labels, indices):
        print(f"     {index:>8}  {label}")
    system_labels = [label for label in labels if label.startswith("System Audio")]
    check("system audio listed once per output endpoint", len(system_labels) >= 1,
          str(system_labels))
    check("system audio follows the microphones",
          labels and labels[-1] == system_labels[-1] if system_labels else False)
    check("system audio uses the loopback index space",
          any(system_audio.is_system_audio_device(i) for i in indices),
          str([i for i in indices if system_audio.is_system_audio_device(i)]))
    check("a microphone is still selected by default",
          not system_audio.is_system_audio_device(combo.audio_devices[combo.currentIndex()][0]),
          combo.currentText())

    emitted = []
    combo.device_changed.connect(emitted.append)
    system_row = next(i for i, label in enumerate(labels) if label.startswith("System Audio"))
    combo.setCurrentIndex(system_row)
    check("selecting system audio emits its loopback index",
          emitted and system_audio.is_system_audio_device(emitted[-1]), str(emitted))
    combo.resize(360, 30)
    combo_path = os.path.join(out_dir, "system_audio_combo.png")
    combo.grab().save(combo_path)
    print(f"     screenshot: {combo_path}")

    print("\n2. live recording widget")
    widget = RecordingTranscriberWidget()
    widget.resize(720, 420)
    widget.show()
    app.processEvents()
    widget_combo = widget.audio_devices_combo_box
    widget_labels = [widget_combo.itemText(i) for i in range(widget_combo.count())]
    widget_system_row = next(
        (i for i, label in enumerate(widget_labels) if label.startswith("System Audio")), None
    )
    check("recording widget lists system audio", widget_system_row is not None,
          str([label for label in widget_labels if label.startswith("System Audio")]))
    if widget_system_row is None:
        return 1

    widget_combo.setCurrentIndex(widget_system_row)
    app.processEvents()
    listener = widget.recording_amplitude_listener
    check("amplitude listener uses the loopback source",
          isinstance(getattr(listener, "stream", None), system_audio.SystemAudioStream),
          type(getattr(listener, "stream", None)).__name__)
    check("device sample rate for the widget is 16000", widget.device_sample_rate == 16000,
          str(widget.device_sample_rate))

    levels = []
    listener.amplitude_changed.connect(levels.append, Qt.ConnectionType.DirectConnection)

    wav_path = os.path.join(tempfile.gettempdir(), "buzz_ui_probe.wav")
    write_test_wav(wav_path)
    print("     playing a tone so the meter has something to show...")
    subprocess.Popen([sys.executable, "-c",
                      f"import winsound; winsound.PlaySound(r'{wav_path}', "
                      f"winsound.SND_FILENAME)"])
    for _ in range(30):
        app.processEvents()
        time.sleep(0.1)
        if levels and max(levels) > 0.0005:
            break
    check("meter received system audio levels", len(levels) > 0 and max(levels) > 0.0005,
          f"{len(levels)} updates, peak {max(levels) if levels else 0:.5f}")

    app.processEvents()
    widget_path = os.path.join(out_dir, "system_audio_live_recording.png")
    widget.grab().save(widget_path)
    print(f"     screenshot: {widget_path}")

    # Leave the microphone listener running? No: shut the stream down cleanly.
    if listener is not None:
        listener.stop_recording()
    app.processEvents()

    print()
    if failures:
        print(f"FAILED: {len(failures)} check(s): {failures}")
        return 1
    print("ALL CHECKS PASSED")
    return 0


if __name__ == "__main__":
    sys.exit(main())
