"""Capture what the computer is playing (WASAPI loopback) as an input device.

sounddevice/PortAudio cannot expose a WASAPI *render* endpoint as a capture
device: loopback capture means opening the output endpoint itself with
``AUDCLNT_STREAMFLAGS_LOOPBACK``, which upstream PortAudio does not implement.
``pyaudiowpatch`` is a PyAudio build whose Windows WASAPI backend does, so it is
used for system audio only, while microphone capture and playback stay on
sounddevice. Two builds of PortAudio do coexist in one process: a sounddevice
microphone stream and a loopback stream were verified running side by side.

Measured on Windows 11 (Realtek WASAPI, 48 kHz stereo), see
``tests/manual/system_audio_probe.py``:

* the loopback stream delivers packets continuously, including zeros while the
  endpoint is idle, and the captured timeline matches wall clock. A silence
  keep-alive render stream is therefore not needed; the "silence gap" reported
  for NAudio/C++ implementations did not reproduce here.
* an endpoint must be captured at its mix rate: PortAudio shared mode refuses
  any other sample rate. The stream therefore resamples to 16 kHz mono, which is
  what Whisper expects.

Loopback devices are published in the same integer index space as sounddevice
devices, offset by ``SYSTEM_AUDIO_INDEX_BASE``, so code that passes a device
index around keeps working unchanged.
"""

import logging
import queue
import sys
import threading
from functools import lru_cache
from typing import Callable, Dict, List, Optional, Tuple

import numpy as np

SYSTEM_AUDIO_INDEX_BASE = 1_000_000

# Whisper's rate; the loopback stream always delivers this after resampling.
SYSTEM_AUDIO_SAMPLE_RATE = 16000

# Native blocks buffered before resampling. Large enough that the resampler
# never has to deal with a block shorter than its interpolation stride.
_MIN_NATIVE_BLOCK = 4096
_QUEUE_BLOCKS = 64


def _import_pyaudiowpatch():
    try:
        import pyaudiowpatch
    except Exception:  # not installed, or not Windows
        return None
    return pyaudiowpatch


def is_available() -> bool:
    return sys.platform == "win32" and _import_pyaudiowpatch() is not None


def is_system_audio_device(device_index: Optional[int]) -> bool:
    return device_index is not None and int(device_index) >= SYSTEM_AUDIO_INDEX_BASE


def _native_index(device_index: int) -> int:
    return int(device_index) - SYSTEM_AUDIO_INDEX_BASE


def _strip_loopback_suffix(name: str) -> str:
    for suffix in (" [Loopback]", " [loopback]"):
        if name.endswith(suffix):
            return name[: -len(suffix)]
    return name


@lru_cache(maxsize=None)
def _device_cache() -> Dict[int, dict]:
    """Loopback devices, keyed by native pyaudiowpatch index.

    Cached for the process lifetime: the list changes only when an output device
    is plugged in, and Buzz already refreshes PortAudio's list on device changes.
    Call ``reset_cache()`` after such an event.
    """
    pyaudiowpatch = _import_pyaudiowpatch()
    if pyaudiowpatch is None:
        return {}

    devices: Dict[int, dict] = {}
    pa = pyaudiowpatch.PyAudio()
    try:
        try:
            wasapi = pa.get_host_api_info_by_type(pyaudiowpatch.paWASAPI)
        except Exception:
            logging.debug("WASAPI host API not available, no system audio devices")
            return {}
        default_out_index = wasapi.get("defaultOutputDevice", -1)
        default_out_name = ""
        if default_out_index is not None and default_out_index >= 0:
            default_out_name = pa.get_device_info_by_index(default_out_index).get("name", "")

        for i in range(pa.get_device_count()):
            info = pa.get_device_info_by_index(i)
            if not info.get("isLoopbackDevice"):
                continue
            channels = int(info.get("maxInputChannels", 2)) or 2
            name = info.get("name", "")
            devices[i] = {
                "index": SYSTEM_AUDIO_INDEX_BASE + i,
                "native_index": i,
                "name": name,
                "label": _strip_loopback_suffix(name),
                # Match the default *output* by name: the first loopback device is
                # often HDMI or a virtual sink that stays silent.
                "is_default": bool(default_out_name and default_out_name in name),
                "channels": min(channels, 2),
                "sample_rate": int(info.get("defaultSampleRate", 48000)),
            }
    except Exception:
        logging.exception("Could not list WASAPI loopback devices")
    finally:
        pa.terminate()
    return devices


def reset_cache() -> None:
    _device_cache.cache_clear()


def system_audio_devices() -> List[Tuple[int, str]]:
    """[(device_index, label)] for the device combo box, default output first."""
    devices = list(_device_cache().values())
    devices.sort(key=lambda d: (not d["is_default"], d["label"].lower()))
    return [(d["index"], d["label"]) for d in devices]


def get_device_info(device_index: int) -> dict:
    """Info for a system audio device index (raises KeyError when unknown)."""
    info = _device_cache().get(_native_index(device_index))
    if info is None:
        reset_cache()
        info = _device_cache().get(_native_index(device_index))
    if info is None:
        raise KeyError(f"Unknown system audio device: {device_index}")
    return info


def default_device_index() -> Optional[int]:
    for info in _device_cache().values():
        if info["is_default"]:
            return info["index"]
    return None


class _LowPass:
    """Windowed-sinc FIR low pass, applied block by block with carried state."""

    def __init__(self, cutoff: float, sample_rate: float, taps: int = 64):
        n = np.arange(taps) - (taps - 1) / 2
        window = np.hamming(taps)
        h = np.sinc(2 * cutoff / sample_rate * n) * window
        self._h = (h / h.sum()).astype(np.float32)
        self._state = np.zeros(taps - 1, dtype=np.float32)

    def process(self, block: np.ndarray) -> np.ndarray:
        if block.size == 0:
            return block
        extended = np.concatenate([self._state, block])
        convolved = np.convolve(extended, self._h)
        start = self._h.size - 1
        out = convolved[start:start + block.size].astype(np.float32)
        self._state = extended[-(self._h.size - 1):]
        return out


class _Resampler:
    """Anti-aliased linear resampler with phase carried across blocks."""

    def __init__(self, source_rate: int, target_rate: int):
        self._step = float(source_rate) / float(target_rate)
        self._identity = abs(self._step - 1.0) < 1e-9
        # Cut just below the target Nyquist so downsampling does not alias.
        self._lowpass = None if self._identity else _LowPass(
            cutoff=0.45 * target_rate, sample_rate=source_rate
        )
        self._pos = 1.0  # position of the next output sample, in extended block coords
        self._last = np.float32(0.0)

    def process(self, block: np.ndarray) -> np.ndarray:
        if block.size == 0:
            return block.astype(np.float32)
        if self._identity:
            return block.astype(np.float32)

        filtered = self._lowpass.process(block.astype(np.float32))
        extended = np.empty(filtered.size + 1, dtype=np.float32)
        extended[0] = self._last
        extended[1:] = filtered

        positions = np.arange(self._pos, extended.size - 1, self._step)
        if positions.size == 0:
            self._pos -= extended.size - 1
            self._last = extended[-1]
            return np.zeros(0, dtype=np.float32)

        out = np.interp(positions, np.arange(extended.size), extended).astype(np.float32)
        # The next extended block starts at this block's last sample.
        self._pos = positions[-1] + self._step - filtered.size
        self._last = extended[-1]
        return out


class SystemAudioStream:
    """The subset of ``sounddevice.InputStream`` Buzz uses, over a loopback endpoint.

    The callback receives mono float32 frames at ``samplerate`` (the PortAudio
    callback gets the endpoint's native rate and channel count; downmix and
    resampling happen on a worker thread, never in the audio callback).
    """

    def __init__(
        self,
        device: int,
        samplerate: Optional[int] = None,
        dtype: str = "float32",
        channels: int = 1,
        callback: Optional[Callable] = None,
        blocksize: int = 1024,
        on_lost: Optional[Callable[[str], None]] = None,
    ):
        if dtype != "float32":
            raise ValueError("SystemAudioStream only supports dtype='float32'")
        self.device = int(device)
        self.channels = channels
        self.callback = callback
        self.blocksize = blocksize
        self.on_lost = on_lost

        info = get_device_info(self.device)
        self._native_rate = int(info["sample_rate"])
        self._native_channels = int(info["channels"])
        self.samplerate = float(samplerate or self._native_rate)
        self._resampler = _Resampler(self._native_rate, int(self.samplerate)) \
            if int(self.samplerate) != self._native_rate else None

        self._pyaudio = None
        self._stream = None
        self._worker = None
        self._queue: "queue.Queue[np.ndarray]" = queue.Queue(maxsize=_QUEUE_BLOCKS)
        self._running = threading.Event()
        self._closed = False
        self._dropped_blocks = 0
        self._lost_reported = False

    # -- lifecycle ---------------------------------------------------------

    def start(self) -> "SystemAudioStream":
        if self._closed:
            raise RuntimeError("SystemAudioStream is closed")
        if self._running.is_set():
            return self
        self._open_stream()
        self._running.set()
        self._worker = threading.Thread(
            target=self._worker_loop, name="buzz-system-audio", daemon=True
        )
        self._worker.start()
        logging.debug(
            "System audio capture started: device %s (%s), %s Hz -> %s Hz mono",
            self.device, get_device_info(self.device)["label"],
            self._native_rate, int(self.samplerate),
        )
        return self

    def stop(self) -> None:
        self._running.clear()
        self._close_stream()
        worker = self._worker
        if worker is not None and worker.is_alive():
            worker.join(timeout=2)
        self._worker = None

    def close(self) -> None:
        self.stop()
        if not self._closed:
            self._closed = True
            pyaudio = self._pyaudio
            self._pyaudio = None
            if pyaudio is not None:
                try:
                    pyaudio.terminate()
                except Exception:
                    logging.debug("Could not terminate PyAudio", exc_info=True)

    def __enter__(self) -> "SystemAudioStream":
        return self.start()

    def __exit__(self, *args) -> None:
        self.close()

    @property
    def is_active(self) -> bool:
        return self._stream is not None and self._running.is_set()

    # -- capture -----------------------------------------------------------

    def _open_stream(self) -> None:
        pyaudiowpatch = _import_pyaudiowpatch()
        if pyaudiowpatch is None:
            raise RuntimeError("pyaudiowpatch is not available")
        if self._pyaudio is None:
            self._pyaudio = pyaudiowpatch.PyAudio()
        self._pyaudio_module = pyaudiowpatch
        self._stream = self._pyaudio.open(
            format=pyaudiowpatch.paFloat32,
            channels=self._native_channels,
            rate=self._native_rate,
            input=True,
            input_device_index=get_device_info(self.device)["native_index"],
            frames_per_buffer=self.blocksize,
            stream_callback=self._audio_callback,
        )
        self._stream.start_stream()

    def _close_stream(self) -> None:
        stream, self._stream = self._stream, None
        if stream is None:
            return
        try:
            if stream.is_active():
                stream.stop_stream()
            stream.close()
        except Exception:
            logging.debug("Error closing system audio stream", exc_info=True)

    def _audio_callback(self, in_data, frame_count, time_info, status_flags):
        """PortAudio thread: copy the block and return. No I/O, no allocation."""
        if not self._running.is_set():
            return (None, self._pyaudio_module.paContinue)
        # np.frombuffer keeps the bytes object alive, so this is a zero-copy read.
        block = np.frombuffer(in_data, dtype=np.float32)
        try:
            self._queue.put_nowait(block)
        except queue.Full:
            self._dropped_blocks += 1
            if self._dropped_blocks % 100 == 1:
                logging.warning(
                    "System audio queue full, dropped %s block(s) so far",
                    self._dropped_blocks,
                )
        return (None, self._pyaudio_module.paContinue)

    def _worker_loop(self) -> None:
        pending = np.zeros(0, dtype=np.float32)
        while self._running.is_set() or not self._queue.empty():
            try:
                block = self._queue.get(timeout=0.2)
            except queue.Empty:
                self._check_stream_health()
                continue
            pending = np.concatenate([pending, block])
            # Small wakeups are merged, so the resampler never sees a block
            # shorter than its interpolation stride.
            if pending.size < _MIN_NATIVE_BLOCK and self._running.is_set():
                continue
            self._deliver(pending)
            pending = np.zeros(0, dtype=np.float32)

        # Don't drop the last fraction of a second when recording stops.
        if pending.size:
            self._deliver(pending)
        self._check_stream_health()

    def _deliver(self, pending: np.ndarray) -> None:
        # Defensive: never feed a non-finite or absurdly loud block to Whisper
        # (a bad capture buffer would otherwise become a burst of noise).
        if pending.size:
            peaks = float(np.abs(pending).max())
            if not np.isfinite(pending).all() or peaks > 8.0:
                logging.debug(
                    "Dropping implausible system audio block (peak %.3f, %s samples)",
                    peaks, pending.size,
                )
                return
            pending = np.clip(pending, -2.0, 2.0)

        if self._native_channels > 1:
            frames = pending.size // self._native_channels
            mono = pending[: frames * self._native_channels].reshape(
                frames, self._native_channels
            ).mean(axis=1).astype(np.float32)
        else:
            mono = pending.astype(np.float32)

        if self._resampler is not None:
            mono = self._resampler.process(mono)
        if mono.size == 0 or self.callback is None:
            return
        try:
            self.callback(mono.reshape(-1, 1), mono.size, None, None)
        except Exception:
            logging.exception("System audio callback failed")

    # -- device changes ----------------------------------------------------

    def _check_stream_health(self) -> None:
        """Reopen the endpoint when Windows invalidates it (unplug, default change)."""
        if not self._running.is_set() or self._stream is None:
            return
        try:
            alive = self._stream.is_active()
        except Exception:
            alive = False
        if alive:
            return

        logging.warning("System audio endpoint stopped, reopening: %s", self.device)
        self._close_stream()
        for attempt, device in enumerate((self.device, default_device_index())):
            if device is None:
                continue
            if attempt == 1:
                logging.warning(
                    "Falling back to the default output device for system audio: %s",
                    device,
                )
                self.device = device
                info = get_device_info(device)
                self._native_rate = int(info["sample_rate"])
                self._native_channels = int(info["channels"])
                self._resampler = (
                    _Resampler(self._native_rate, int(self.samplerate))
                    if int(self.samplerate) != self._native_rate else None
                )
            try:
                self._open_stream()
                self._lost_reported = False
                logging.info("System audio capture reopened on device %s", self.device)
                return
            except Exception:
                logging.warning("Could not reopen system audio on %s", device, exc_info=True)

        self._running.clear()
        if self.on_lost is not None and not self._lost_reported:
            self._lost_reported = True
            try:
                self.on_lost(
                    "System audio device was disconnected. Select the output "
                    "device again to keep recording."
                )
            except Exception:
                logging.exception("on_lost callback failed")
