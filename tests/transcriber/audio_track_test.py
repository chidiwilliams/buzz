import subprocess
import wave
from unittest.mock import Mock

import numpy as np
import pytest
from PyQt6.QtCore import QCoreApplication

from buzz import file_transcriber_queue_worker as queue_worker
from buzz.transcriber.transcriber import (
    FileTranscriptionOptions,
    FileTranscriptionTask,
    TranscriptionOptions,
)

FIRST_TRACK = ["-f", "lavfi", "-i", "sine=frequency=440:duration=2"]
SECOND_TRACK = ["-f", "lavfi", "-i", "sine=frequency=880:duration=2"]


def make_media(path, *args) -> str:
    subprocess.run(
        ["ffmpeg", "-nostdin", "-loglevel", "error", *args, str(path)], check=True
    )
    return str(path)


def wav_format(path):
    with wave.open(path) as wav:
        return wav.getnchannels(), wav.getframerate()


def read_wav(path):
    with wave.open(path) as wav:
        samples = np.frombuffer(wav.readframes(wav.getnframes()), np.int16)
        return samples, wav.getframerate()


def dominant_frequency(path) -> int:
    samples, rate = read_wav(path)
    spectrum = np.abs(np.fft.rfft(samples))
    return round(np.fft.rfftfreq(len(samples), 1 / rate)[spectrum.argmax()])


@pytest.fixture()
def two_tracks(tmp_path):
    return make_media(
        tmp_path / "two.mka",
        *FIRST_TRACK,
        *SECOND_TRACK,
        "-map",
        "0:a",
        "-map",
        "1:a",
    )


@pytest.fixture()
def worker():
    app = QCoreApplication.instance() or QCoreApplication([])
    worker = queue_worker.FileTranscriberQueueWorker()
    worker.trigger_run.disconnect(worker.run)
    # Stop short of the engines: these tests are about the file they are given
    worker._create_transcriber = Mock()
    worker._setup_transcriber_thread = Mock()
    yield worker
    app.processEvents()


def start(worker, file_path, audio_track):
    task = FileTranscriptionTask(
        file_path=file_path,
        transcription_options=TranscriptionOptions(),
        file_transcription_options=FileTranscriptionOptions(audio_track=audio_track),
        model_path="",
    )
    worker.add_task(task)
    worker.run()
    return task


def test_cut_takes_the_chosen_track(two_tracks, tmp_path):
    track = queue_worker._cut_audio_track(two_tracks, 2, speech_format=True)
    first = queue_worker._cut_audio_track(two_tracks, 1, speech_format=True)

    assert dominant_frequency(track) == 880
    assert dominant_frequency(first) == 440


def test_cut_is_small_unless_speech_extraction_needs_the_original(tmp_path):
    path = make_media(tmp_path / "stereo.mka", *FIRST_TRACK, "-ac", "2", "-ar", "48000")

    small = queue_worker._cut_audio_track(path, 1, speech_format=True)
    as_it_is = queue_worker._cut_audio_track(path, 1, speech_format=False)

    assert wav_format(small) == (1, 16000)
    assert wav_format(as_it_is) == (2, 48000)


def test_cut_keeps_the_timing_of_a_late_track(tmp_path):
    video = ["-f", "lavfi", "-i", "color=size=64x64:duration=3"]
    path = make_media(
        tmp_path / "late.mkv",
        *video,
        *FIRST_TRACK,
        "-itsoffset",
        "1",
        *SECOND_TRACK,
        "-map",
        "0:v",
        "-map",
        "1:a",
        "-map",
        "2:a",
    )

    track = queue_worker._cut_audio_track(path, 2, speech_format=True)
    samples, rate = read_wav(track)

    first_sound = np.argmax(np.abs(samples.astype(int)) > 500) / rate
    assert first_sound == pytest.approx(1.0, abs=0.05)
    assert len(samples) / rate == pytest.approx(3.0, abs=0.05)


def test_no_chosen_track_leaves_the_task_as_it_was(worker, two_tracks, monkeypatch):
    cut = Mock()
    monkeypatch.setattr(queue_worker, "_cut_audio_track", cut)

    task = start(worker, two_tracks, None)

    cut.assert_not_called()
    assert task.file_path == two_tracks
    assert task.original_file_path is None


def test_temporary_track_is_removed_on_success(worker, two_tracks):
    task = start(worker, two_tracks, 2)
    track = worker.track_path
    assert task.file_path == track
    assert task.original_file_path == two_tracks

    worker.on_task_completed([])

    assert not queue_worker.Path(track).exists()


def test_temporary_track_is_removed_on_error(worker, two_tracks):
    start(worker, two_tracks, 2)
    track = worker.track_path

    worker.on_task_error("engine failed")
    worker._on_task_finished()

    assert not queue_worker.Path(track).exists()


def test_temporary_track_is_removed_when_canceled(worker, two_tracks, monkeypatch):
    cut = queue_worker._cut_audio_track
    tracks = []

    def cancel_while_cutting(file_path, audio_track, **kwargs):
        tracks.append(cut(file_path, audio_track, **kwargs))
        worker.cancel_task(worker.current.task.uid)
        return tracks[0]

    monkeypatch.setattr(queue_worker, "_cut_audio_track", cancel_while_cutting)

    start(worker, two_tracks, 2)

    assert not queue_worker.Path(tracks[0]).exists()
    worker._create_transcriber.assert_not_called()


def test_closing_during_the_cut_leaves_no_file_and_starts_no_engine(
    worker, two_tracks, monkeypatch
):
    cut = queue_worker._cut_audio_track
    tracks = []

    def close_while_cutting(file_path, audio_track, **kwargs):
        tracks.append(cut(file_path, audio_track, **kwargs))
        worker.stop()
        return tracks[0]

    monkeypatch.setattr(queue_worker, "_cut_audio_track", close_while_cutting)

    start(worker, two_tracks, 2)

    assert not queue_worker.Path(tracks[0]).exists()
    worker._create_transcriber.assert_not_called()


@pytest.mark.parametrize(
    "source, count",
    [(FIRST_TRACK, 1), (["-f", "lavfi", "-i", "color=duration=1"], 0)],
)
def test_missing_track_says_how_many_there_are(worker, tmp_path, source, count):
    path = make_media(tmp_path / "media.mkv", *source)
    errors = Mock()
    worker.task_error.connect(errors)

    start(worker, path, 2)

    assert errors.call_args.args[1] == (
        f"Audio track 2 not found. Audio tracks in the file: {count}"
    )
    worker._create_transcriber.assert_not_called()


def test_a_file_without_the_track_does_not_stop_the_next_one(
    worker, two_tracks, tmp_path
):
    one_track = make_media(tmp_path / "one.mka", *FIRST_TRACK)
    worker.is_running = True  # queue both before the first one starts
    options = dict(
        transcription_options=TranscriptionOptions(),
        file_transcription_options=FileTranscriptionOptions(audio_track=2),
        model_path="",
    )
    worker.add_task(FileTranscriptionTask(file_path=one_track, **options))
    worker.add_task(FileTranscriptionTask(file_path=two_tracks, **options))
    worker.is_running = False

    worker.run()  # the first fails
    worker.run()  # as the queued trigger_run would

    assert worker.current.task.original_file_path == two_tracks
    worker._setup_transcriber_thread.assert_called_once_with()
