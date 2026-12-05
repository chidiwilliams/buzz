"""GigaAM Multilingual-v2 INT8 file transcription on ONNX Runtime CPU.

The ONNX inference code is adapted from Maksim Popkov's gigaam-onnx
(clients/multi_client.py, 3d24ef78572a367b79ccf3285b67eec4d6401d8a)
and TTS Audio Suite (engines/gigaam_asr/runtime.py and
engines/adapters/asr_gigaam_adapter.py, d40b3275e5284da5676088a3dd5d95e8d18cf272).
See buzz/assets/LICENSE-GigaAM.txt for copyright and license notices.
"""

from collections.abc import Callable, Iterator
from itertools import chain
import json
from math import ceil
from pathlib import Path

import av
import numpy as np

from buzz.transcriber.transcriber import FileTranscriptionTask, Segment
from buzz.whisper_audio import SAMPLE_RATE

_MAX_SAMPLES = 30 * SAMPLE_RATE
_FRAME_SAMPLES = SAMPLE_RATE // 50  # 20 ms for pause detection
_CUE_MAX_FRAMES = 14 * 50
_CUE_MIN_FRAMES = 6 * 50


def _onnx_session(ort, path: Path):
    options = ort.SessionOptions()
    options.intra_op_num_threads = 3
    options.inter_op_num_threads = 1
    options.add_session_config_entry("session.intra_op.allow_spinning", "0")
    session = ort.InferenceSession(
        str(path), sess_options=options, providers=["CPUExecutionProvider"]
    )
    session.disable_fallback()
    return session


class _MultilingualRNNT:
    def __init__(self, package: Path, language: str | None):
        import onnxruntime as ort
        import sentencepiece as spm

        manifest = json.loads((package / "manifest.json").read_text(encoding="utf-8"))
        config = json.loads((package / "config.json").read_text(encoding="utf-8"))["cfg"]
        prefix = manifest["model_name"]
        self.head = manifest["head_order"].index("e2e")
        self.preprocessor = config["preprocessor"]
        if self.preprocessor["sample_rate"] != SAMPLE_RATE:
            raise ValueError("Expected a GigaAM Multilingual-v2 16 kHz snapshot.")

        conditioning = config["language_conditioning"]
        languages = ["auto", *conditioning["languages"]]
        language = (language or "").strip().lower() or "auto"
        if language == "kz":
            language = "kk"
        if language not in languages:
            raise ValueError(
                f"GigaAM does not support language {language!r}. "
                f"Choose from {', '.join(languages)}."
            )
        self.language_vector = np.zeros((1, conditioning["num_slots"]), dtype=np.float32)
        self.language_vector[0, languages.index(language)] = 1

        with np.load(package / f"{prefix}_mel.npz", allow_pickle=False) as mel:
            self.window = mel["window"]
            self.filterbank = mel["filterbank"]
        # Passing bytes also supports Windows cache paths with non-ASCII names.
        tokenizer = package / f"{prefix}_e2e_tokenizer.model"
        self.tokenizer = spm.SentencePieceProcessor(model_proto=tokenizer.read_bytes())
        self.encoder = _onnx_session(ort, package / f"{prefix}_encoder.int8.onnx")
        self.encoder_inputs = [item.name for item in self.encoder.get_inputs()]
        self.advance = _onnx_session(ort, package / f"{prefix}_advance.onnx")

    def transcribe(self, audio: np.ndarray) -> str:
        preprocessor = self.preprocessor
        window_size = preprocessor["win_length"]
        hop_size = preprocessor["hop_length"]
        # Center-free STFT needs a complete window for the last partial hop.
        missing = max(window_size - audio.size, (window_size - audio.size) % hop_size)
        if missing:
            audio = np.pad(audio, (0, missing))
        frames = np.lib.stride_tricks.sliding_window_view(audio, window_size)[::hop_size]
        spectrum = np.fft.rfft(frames * self.window, n=preprocessor["n_fft"])
        power = spectrum.real**2 + spectrum.imag**2
        mel_power = np.einsum("tf,fm->tm", power, self.filterbank)
        features = np.ascontiguousarray(
            np.log(np.clip(mel_power, 1e-9, 1e9)).T[None, :, :], dtype=np.float32
        )
        sizes = np.array([features.shape[-1]], dtype=np.int64)
        lengths, projected = self.encoder.run(
            None, dict(zip(self.encoder_inputs, (features, sizes, self.language_vector), strict=True))
        )
        (tokens,) = self.advance.run(None, {"projected": projected, "lengths": lengths})
        row = tokens[:, self.head, 0]
        return self.tokenizer.decode(row[row >= 0].tolist()).strip()


def _resampled_frames(media, stream):
    resampler = av.AudioResampler(format="s16", layout="mono", rate=SAMPLE_RATE)
    for frame in chain(media.decode(stream), (None,)):
        yield from resampler.resample(frame)


def _media_origin(media) -> int:
    return round((media.start_time or 0) * SAMPLE_RATE / av.time_base)


def _frame_audio(frame) -> np.ndarray:
    return frame.to_ndarray()[0].astype(np.float32) / 32768


def _positioned_frames(media, stream) -> Iterator[tuple[int, av.AudioFrame]]:
    """Reconcile frame PTS with the count of preceding decoded samples."""
    origin = _media_origin(media)
    # Container clock rounding can make adjacent frames overlap or differ by a tick.
    tolerance = ceil((stream.time_base or 0) * SAMPLE_RATE) + 1
    next_sample = 0
    for frame in _resampled_frames(media, stream):
        position = next_sample
        if frame.pts is not None and frame.time_base is not None:
            position = round(frame.pts * frame.time_base * SAMPLE_RATE) - origin
        if position > next_sample + tolerance:
            next_sample = position
        elif position < next_sample - tolerance:
            # Decode once when packets overlap on the presentation timeline.
            overlap = next_sample - position
            if overlap >= frame.samples:
                continue
            frame = av.AudioFrame.from_ndarray(
                frame.to_ndarray()[:, overlap:], format="s16", layout="mono"
            )
            frame.sample_rate = SAMPLE_RATE
        yield next_sample, frame
        next_sample += frame.samples


def _pcm_blocks(media, stream) -> Iterator[tuple[int, np.ndarray]]:
    """Decode bounded PCM blocks carrying their positions on the media timeline."""
    fifo = av.AudioFifo()
    next_sample = 0
    block_size = _MAX_SAMPLES + 1  # One sample of lookahead for a cut at the model limit.
    for position, frame in _positioned_frames(media, stream):
        if fifo.samples and position != next_sample:
            yield next_sample - fifo.samples, _frame_audio(fifo.read())
        # PCM offsets already carry the timing. The FIFO expects consecutive PTS.
        frame.pts = None
        fifo.write(frame)
        next_sample = position + frame.samples
        while fifo.samples >= block_size:
            yield next_sample - fifo.samples, _frame_audio(fifo.read(block_size))
    if fifo.samples:
        yield next_sample - fifo.samples, _frame_audio(fifo.read())


def _quiet_ranges(quiet: np.ndarray) -> np.ndarray:
    return np.flatnonzero(np.diff(quiet, prepend=False, append=False)).reshape(-1, 2).T


def _cut(audio: np.ndarray) -> tuple[int, np.ndarray]:
    limit = min(audio.size, _MAX_SAMPLES)
    frames = audio[: limit // _FRAME_SAMPLES * _FRAME_SAMPLES].reshape(-1, _FRAME_SAMPLES)
    power = np.mean(frames**2, axis=1)
    # Reserve early splits for sustained pauses after enough speech context.
    relative_floor = float(power.max(initial=0)) / 900
    quiet = power <= min(0.0001**2, relative_floor)
    starts, ends = _quiet_ranges(quiet)
    centers = (starts + ends) // 2
    pauses = centers[
        (ends - starts >= 25) & (starts > 0) & (ends < len(power)) & (centers >= 250)
    ]
    if pauses.size:
        limit = int(pauses[0]) * _FRAME_SAMPLES
    elif audio.size > _MAX_SAMPLES and relative_floor:
        # A shorter pause near the limit is preferable to cutting through speech.
        quiet = power[-250:] <= min(0.01**2, relative_floor)
        starts, ends = _quiet_ranges(quiet)
        pauses = ((starts + ends) // 2)[ends - starts >= 8]
        if pauses.size:
            limit = (len(power) - 250 + int(pauses[-1])) * _FRAME_SAMPLES
    return limit, power[: limit // _FRAME_SAMPLES]


def _audio_chunks(
    blocks: Iterator[tuple[int, np.ndarray]],
) -> Iterator[tuple[int, np.ndarray, np.ndarray]]:
    """Partition the PCM at pauses and carry any samples after the cut into the next window."""
    start = 0
    pending = np.empty(0, dtype=np.float32)
    for position, block in chain(blocks, ((None, None),)):
        contiguous = position == start + pending.size
        if contiguous:
            pending = np.concatenate((pending, block)) if pending.size else block
        while pending.size > _MAX_SAMPLES or (not contiguous and pending.size):
            limit, power = _cut(pending)
            yield start, pending[:limit], power
            start += limit
            pending = pending[limit:]
        if not contiguous and block is not None:
            start, pending = position, block


def _subtitle_chunks(
    chunks: Iterator[tuple[int, np.ndarray, np.ndarray]],
) -> Iterator[tuple[int, np.ndarray, np.ndarray]]:
    """Split long cues within each stock window, without shifting the next window."""
    for start, clip, power in chunks:
        while clip.size > _CUE_MAX_FRAMES * _FRAME_SAMPLES:
            # Leave at least 6 seconds on each side of the quietest 140 ms window.
            first = _CUE_MIN_FRAMES
            last = min(_CUE_MAX_FRAMES, len(power) - first)
            smoothed = np.convolve(power[first - 3 : last + 4], np.ones(7), mode="valid")
            boundary = last - int(np.argmin(smoothed[::-1]))
            cut = boundary * _FRAME_SAMPLES
            yield start, clip[:cut], power[:boundary]
            start += cut
            clip = clip[cut:]
            power = power[boundary:]
        yield start, clip, power


def _segment_bounds(
    start: int, clip: np.ndarray, power: np.ndarray
) -> tuple[int, int]:
    # Trim near-digital silence from display times only. Decode the full chunk.
    end = start + clip.size
    first, last = start, end
    floor = min(0.0001**2, float(power.max(initial=0)) / 900)
    frames = np.flatnonzero(power > floor)
    if frames.size:
        margin = SAMPLE_RATE // 10
        first = max(start, start + int(frames[0]) * _FRAME_SAMPLES - margin)
        if not clip[len(power) * _FRAME_SAMPLES :].any():
            last = min(end, start + (int(frames[-1]) + 1) * _FRAME_SAMPLES + margin)
    return first * 1000 // SAMPLE_RATE, last * 1000 // SAMPLE_RATE


def _transcribe_chunk(model, start, clip, power) -> Segment | None:
    if not clip.any():
        return None
    text = model.transcribe(clip)
    if not text:
        return None
    first_ms, last_ms = _segment_bounds(start, clip, power)
    if last_ms > first_ms:
        return Segment(start=first_ms, end=last_ms, text=text)
    return None


def _estimated_samples(media, stream) -> int:
    if stream.duration and stream.time_base:
        if stream.start_time is None:
            return round(stream.duration * stream.time_base * SAMPLE_RATE)
        end = (stream.start_time + stream.duration) * stream.time_base
        return round(end * SAMPLE_RATE) - _media_origin(media)
    return (media.duration or 0) * SAMPLE_RATE // av.time_base


def _transcribe_audio(path, model, progress_callback, *, short_segments=False) -> list[Segment]:
    segments = []
    progress = 0
    with av.open(path, metadata_errors="ignore") as media:
        stream = media.streams.best("audio")
        if stream is None:
            raise ValueError("No audio streams found.")
        estimated_samples = _estimated_samples(media, stream)
        chunks = _audio_chunks(_pcm_blocks(media, stream))
        if short_segments:
            chunks = _subtitle_chunks(chunks)
        for start, clip, power in chunks:
            segment = _transcribe_chunk(model, start, clip, power)
            if segment is not None:
                segments.append(segment)
            end = start + clip.size
            if 0 < end < estimated_samples:
                percent = end * 100 // estimated_samples
                if percent > progress:
                    progress = percent
                    progress_callback(progress)
    return segments


def transcribe_gigaam(
    task: FileTranscriptionTask, progress_callback: Callable[[int], None]
) -> list[Segment]:
    """Transcribe a local file and return approximate phrase boundaries in milliseconds."""
    if not task.file_path:
        raise ValueError("GigaAM requires an audio file.")
    progress_callback(0)
    model = _MultilingualRNNT(Path(task.model_path), task.transcription_options.language)
    segments = _transcribe_audio(
        task.file_path, model, progress_callback,
        short_segments=task.transcription_options.gigaam_short_segments,
    )
    progress_callback(100)
    return segments
