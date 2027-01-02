import os
import shutil
from pathlib import Path
from unittest.mock import Mock

import pytest

from buzz.sounddevice_player import AudioFilePlayer
from yt_dlp.utils import DownloadCancelled

from buzz.transcriber.file_transcriber import (
    DOWNLOAD_CANCELED_MESSAGE,
    FileTranscriber,
    _downloaded_file_path,
)
from buzz.transcriber.transcriber import (
    FileTranscriptionOptions,
    FileTranscriptionTask,
    OutputFormat,
    Segment,
    TranscriptionOptions,
)
from tests.audio import test_audio_path


class ConcreteFileTranscriber(FileTranscriber):
    def transcribe(self):
        return []


def fake_popen(returncode=0, stderr=b"", on_communicate=None):
    """Return a subprocess.Popen stand-in for the ffmpeg conversion."""

    class FakePopen:
        instances = []

        def __init__(self, command, **_kwargs):
            self.command = command
            self.returncode = None
            self.killed = False
            FakePopen.instances.append(self)

        def poll(self):
            return self.returncode

        def kill(self):
            self.killed = True

        def communicate(self):
            if on_communicate is not None:
                on_communicate(self)
            self.returncode = -9 if self.killed else returncode
            return b"", b"" if self.killed else stderr

    return FakePopen


class FakeYoutubeDL:
    """yt-dlp stand-in that "downloads" ``downloaded_file``."""

    downloaded_file: Path = None
    on_extract = None

    def __init__(self, options):
        self.options = options

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        pass

    def extract_info(self, _url, download):
        assert download
        if self.on_extract is not None:
            type(self).on_extract(self)
        return {"filepath": str(self.downloaded_file)}


def make_transcriber() -> ConcreteFileTranscriber:
    return ConcreteFileTranscriber(
        FileTranscriptionTask(
            transcription_options=TranscriptionOptions(),
            file_transcription_options=FileTranscriptionOptions(),
            model_path="",
            url="https://example.com/video",
            source=FileTranscriptionTask.Source.URL_IMPORT,
        )
    )


def test_url_preparation_exception_is_reported(monkeypatch):
    transcriber = make_transcriber()
    error = Mock()
    completed = Mock()
    transcribe = Mock()
    transcriber.error.connect(error)
    transcriber.completed.connect(completed)
    monkeypatch.setattr(transcriber, "transcribe", transcribe)
    monkeypatch.setattr(
        "buzz.transcriber.file_transcriber.tempfile.mkdtemp",
        Mock(side_effect=OSError("temporary directory unavailable")),
    )

    transcriber.download()

    error.assert_called_once_with("temporary directory unavailable")
    completed.assert_not_called()
    transcribe.assert_not_called()


def test_run_never_downloads_url_task(monkeypatch):
    """A stale file_path from an earlier run must not skip a fresh download,
    so downloading lives only in download()."""
    transcriber = make_transcriber()
    transcriber.transcription_task.file_path = "/missing/previous-download.wav"
    download = Mock()
    monkeypatch.setattr(transcriber, "_download_from_url", download)
    completed = Mock()
    transcriber.completed.connect(completed)

    transcriber.run()

    download.assert_not_called()
    completed.assert_called_once_with([])


@pytest.mark.parametrize(
    "title",
    [
        "中文标题 | QVD-123.",
        "foo:bar?.wav",
        "trailing-dot.",
        "trailing-space ",
        "emoji-🚀",
    ],
)
def test_url_download_uses_reported_path_instead_of_title(
    monkeypatch, tmp_path, title
):
    transcriber = make_transcriber()
    calls = {}

    class FakeYoutubeDL:
        def __init__(self, options):
            calls["options"] = options

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            pass

        def extract_info(self, url, download):
            calls["extract_info"] = (url, download)
            downloaded_file = tmp_path / "actual-yt-dlp-output.m4a"
            downloaded_file.write_bytes(b"downloaded audio")
            return {
                "id": "dQw4w9WgXcQ",
                "title": title,
                "requested_downloads": [{"filepath": str(downloaded_file)}],
            }

    def write_wav(process):
        calls["ffmpeg"] = process.command
        Path(process.command[-1]).write_bytes(b"wav audio")

    monkeypatch.setattr("yt_dlp.YoutubeDL", FakeYoutubeDL)
    monkeypatch.setattr(
        "buzz.transcriber.file_transcriber.subprocess.Popen",
        fake_popen(on_communicate=write_wav),
    )

    # Left over from an earlier run whose speech extraction used another download.
    transcriber.transcription_task.original_file_path = "/tmp/previous/audio.wav"

    assert transcriber._download_from_url()

    assert transcriber.transcription_task.original_file_path is None
    assert calls["extract_info"] == (transcriber.transcription_task.url, True)
    assert Path(calls["options"]["outtmpl"]).name == "source.%(ext)s"
    assert calls["ffmpeg"][calls["ffmpeg"].index("-i") + 1] == str(
        tmp_path / "actual-yt-dlp-output.m4a"
    )
    assert Path(transcriber.transcription_task.file_path).is_file()
    assert Path(transcriber.transcription_task.file_path).name == "audio.wav"
    assert transcriber.transcription_task.display_name == title
    assert transcriber.transcription_task.media_id == "dQw4w9WgXcQ"
    assert title not in " ".join(calls["ffmpeg"])


@pytest.mark.parametrize(
    "data,expected",
    [
        # DASH and HLS fragments report no size at all on the first fragments,
        # then only an estimate.
        ({"status": "downloading", "downloaded_bytes": 1024}, None),
        (
            {
                "status": "downloading",
                "downloaded_bytes": 512,
                "total_bytes_estimate": 2048,
            },
            0.25,
        ),
        (
            {"status": "downloading", "downloaded_bytes": 512, "total_bytes": 1024},
            0.5,
        ),
        # An estimate can undershoot the real size.
        (
            {
                "status": "downloading",
                "downloaded_bytes": 4096,
                "total_bytes_estimate": 2048,
            },
            1.0,
        ),
        ({"status": "downloading", "downloaded_bytes": 1, "total_bytes": 0}, None),
        ({"status": "finished", "downloaded_bytes": 1024}, None),
    ],
)
def test_download_progress_survives_missing_total_bytes(data, expected):
    """Segmented downloads must not fail with Failed ('total_bytes')."""
    transcriber = make_transcriber()
    progress = Mock()
    transcriber.download_progress.connect(progress)

    transcriber.on_download_progress(data)

    if expected is None:
        progress.assert_not_called()
    else:
        progress.assert_called_once_with(expected)


def test_downloaded_file_path_rejects_missing_reported_file(tmp_path):
    missing = tmp_path / "missing.webm"

    with pytest.raises(
        FileNotFoundError, match=r"yt-dlp output does not exist: .*missing\.webm"
    ):
        _downloaded_file_path({"filepath": str(missing)})


def test_url_download_takes_only_the_linked_video_of_a_playlist(monkeypatch, tmp_path):
    transcriber = make_transcriber()
    options = {}
    downloaded_file = tmp_path / "source.webm"
    downloaded_file.write_bytes(b"downloaded audio")
    monkeypatch.setattr(FakeYoutubeDL, "downloaded_file", downloaded_file)
    monkeypatch.setattr(
        FakeYoutubeDL, "on_extract", lambda ydl: options.update(ydl.options)
    )
    monkeypatch.setattr("yt_dlp.YoutubeDL", FakeYoutubeDL)
    monkeypatch.setattr(
        "buzz.transcriber.file_transcriber.subprocess.Popen", fake_popen()
    )

    transcriber._download_from_url()

    assert options["noplaylist"] is True


def test_url_download_rejects_ffmpeg_failure_with_empty_stderr(
    monkeypatch, tmp_path
):
    transcriber = make_transcriber()
    error = Mock()
    transcriber.error.connect(error)
    downloaded_file = tmp_path / "CVSS9#"
    downloaded_file.write_bytes(b"downloaded audio")

    class FakeYoutubeDL:
        def __init__(self, _options):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            pass

        def extract_info(self, _url, download):
            assert download
            return {"filepath": str(downloaded_file)}

    monkeypatch.setattr("yt_dlp.YoutubeDL", FakeYoutubeDL)
    monkeypatch.setattr(
        "buzz.transcriber.file_transcriber.subprocess.Popen", fake_popen(returncode=1)
    )

    assert not transcriber._download_from_url()

    assert transcriber.transcription_task.file_path is None
    error.assert_called_once_with(
        "Error processing downloaded audio: ffmpeg exited with code 1"
    )


def test_url_download_rejects_missing_ffmpeg_output(monkeypatch, tmp_path):
    transcriber = make_transcriber()
    error = Mock()
    transcriber.error.connect(error)
    downloaded_file = tmp_path / "CVSS9#"
    downloaded_file.write_bytes(b"downloaded audio")

    class FakeYoutubeDL:
        def __init__(self, _options):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            pass

        def extract_info(self, _url, download):
            assert download
            return {"filepath": str(downloaded_file)}

    monkeypatch.setattr("yt_dlp.YoutubeDL", FakeYoutubeDL)
    monkeypatch.setattr(
        "buzz.transcriber.file_transcriber.subprocess.Popen", fake_popen()
    )

    assert not transcriber._download_from_url()

    assert transcriber.transcription_task.file_path is None
    error.assert_called_once()
    assert error.call_args.args[0].startswith("FFmpeg output does not exist:")


def test_stop_aborts_yt_dlp_at_next_progress_update():
    transcriber = make_transcriber()
    transcriber.stop()

    with pytest.raises(DownloadCancelled):
        transcriber.on_download_progress({"status": "downloading"})


def test_stop_during_yt_dlp_reports_cancel_and_skips_ffmpeg(monkeypatch, tmp_path):
    transcriber = make_transcriber()
    error = Mock()
    transcriber.error.connect(error)

    class CanceledYoutubeDL(FakeYoutubeDL):
        def extract_info(self, _url, download):
            transcriber.stop()
            # yt-dlp re-raises what the progress hook raises.
            self.options["progress_hooks"][0]({"status": "downloading"})

    popen = fake_popen()
    monkeypatch.setattr(
        "yt_dlp.YoutubeDL", CanceledYoutubeDL
    )
    monkeypatch.setattr("buzz.transcriber.file_transcriber.subprocess.Popen", popen)

    assert not transcriber._download_from_url()

    error.assert_called_once_with(DOWNLOAD_CANCELED_MESSAGE)
    assert popen.instances == []
    assert transcriber.transcription_task.file_path is None


@pytest.mark.parametrize("stop_before_publish", [False, True])
def test_stop_kills_ffmpeg_conversion(monkeypatch, tmp_path, stop_before_publish):
    transcriber = make_transcriber()
    error = Mock()
    transcriber.error.connect(error)
    downloaded_file = tmp_path / "source.m4a"
    downloaded_file.write_bytes(b"downloaded audio")
    monkeypatch.setattr(FakeYoutubeDL, "downloaded_file", downloaded_file)
    monkeypatch.setattr("yt_dlp.YoutubeDL", FakeYoutubeDL)

    if stop_before_publish:
        # stop() lands after yt-dlp finished but before Popen is published.
        monkeypatch.setattr(
            FakeYoutubeDL, "on_extract", lambda _ydl: transcriber.stop()
        )
        popen = fake_popen()
    else:
        popen = fake_popen(on_communicate=lambda _process: transcriber.stop())
    monkeypatch.setattr("buzz.transcriber.file_transcriber.subprocess.Popen", popen)

    assert not transcriber._download_from_url()

    assert popen.instances[0].killed
    error.assert_called_once_with(DOWNLOAD_CANCELED_MESSAGE)
    assert transcriber.transcription_task.file_path is None


def make_folder_watch_transcriber(
    input_directory: Path, output_directory: Path, delete_source_file: bool = False
):
    audio_path = input_directory / "audio.mp3"
    shutil.copy(test_audio_path, audio_path)

    return ConcreteFileTranscriber(
        FileTranscriptionTask(
            transcription_options=TranscriptionOptions(),
            file_transcription_options=FileTranscriptionOptions(
                file_paths=[str(audio_path)]
            ),
            model_path="",
            file_path=str(audio_path),
            original_file_path=str(audio_path),
            output_directory=str(output_directory),
            source=FileTranscriptionTask.Source.FOLDER_WATCH,
            delete_source_file=delete_source_file,
        )
    )


def test_folder_watch_move_keeps_audio_playable(tmp_path):
    """The task must follow the moved file so the audio stays playable."""
    input_directory = tmp_path / "input"
    output_directory = tmp_path / "output"
    input_directory.mkdir()
    output_directory.mkdir()

    transcriber = make_folder_watch_transcriber(input_directory, output_directory)
    source_path = transcriber.transcription_task.file_path

    transcriber.run()

    moved_path = output_directory / "audio.mp3"
    assert not os.path.exists(source_path)
    assert moved_path.is_file()
    assert transcriber.transcription_task.file_path == str(moved_path)
    assert transcriber.transcription_task.original_file_path == str(moved_path)

    player = AudioFilePlayer(transcriber.transcription_task.file_path)
    try:
        assert player.ready
        assert player.duration_ms > 0
    finally:
        player.close()


def test_folder_watch_move_happens_before_completed(tmp_path):
    """``completed`` carries the moved path, so the DB record can follow it."""
    input_directory = tmp_path / "input"
    output_directory = tmp_path / "output"
    input_directory.mkdir()
    output_directory.mkdir()

    transcriber = make_folder_watch_transcriber(input_directory, output_directory)
    paths_on_completed = []
    transcriber.completed.connect(
        lambda _segments: paths_on_completed.append(
            transcriber.transcription_task.file_path
        )
    )

    transcriber.run()

    assert paths_on_completed == [str(output_directory / "audio.mp3")]


def test_folder_watch_keeps_file_when_output_is_input_directory(tmp_path):
    """Moving a file onto itself must not lose it (input == output directory)."""
    directory = tmp_path / "watched"
    directory.mkdir()

    transcriber = make_folder_watch_transcriber(directory, directory)
    source_path = transcriber.transcription_task.file_path

    transcriber.run()

    assert os.path.isfile(source_path)
    assert transcriber.transcription_task.file_path == source_path

    player = AudioFilePlayer(source_path)
    try:
        assert player.ready
    finally:
        player.close()


def test_folder_watch_creates_output_directory_before_move(tmp_path):
    """The drive of the output directory may be connected after the file was found."""
    input_directory = tmp_path / "input"
    output_directory = tmp_path / "output" / "subfolder"
    input_directory.mkdir()

    transcriber = make_folder_watch_transcriber(input_directory, output_directory)
    source_path = transcriber.transcription_task.file_path

    transcriber.run()

    assert not os.path.exists(source_path)
    assert (output_directory / "audio.mp3").is_file()


def test_folder_watch_keeps_source_file_when_output_directory_cannot_be_created(
    tmp_path,
):
    """Without an output directory there is no exported transcript, so the
    source file must not be deleted."""
    input_directory = tmp_path / "input"
    input_directory.mkdir()
    drive = tmp_path / "drive"
    drive.touch()

    transcriber = make_folder_watch_transcriber(
        input_directory, drive / "output", delete_source_file=True
    )
    completed = Mock()
    transcriber.completed.connect(completed)

    transcriber.run()

    completed.assert_called_once_with([])
    assert os.path.isfile(transcriber.transcription_task.file_path)


@pytest.mark.parametrize(
    "taken_names,expected_name",
    [
        (["audio.mp3"], "audio (1).mp3"),
        (["audio.mp3", "audio (1).mp3"], "audio (2).mp3"),
    ],
    ids=["one_earlier_file", "two_earlier_files"],
)
def test_folder_watch_move_keeps_earlier_files_with_same_name(
    tmp_path, taken_names, expected_name
):
    """Recorders reuse names like "Recording.m4a" once the last file has been
    moved out. An earlier file in the output directory must not be replaced."""
    input_directory = tmp_path / "input"
    output_directory = tmp_path / "output"
    input_directory.mkdir()
    output_directory.mkdir()
    for name in taken_names:
        (output_directory / name).write_bytes(f"earlier {name}".encode())

    transcriber = make_folder_watch_transcriber(input_directory, output_directory)
    source_path = transcriber.transcription_task.file_path
    source_bytes = Path(source_path).read_bytes()

    transcriber.run()

    moved_path = output_directory / expected_name
    assert sorted(os.listdir(output_directory)) == sorted(taken_names + [expected_name])
    for name in taken_names:
        assert (output_directory / name).read_bytes() == f"earlier {name}".encode()
    assert not os.path.exists(source_path)
    assert moved_path.read_bytes() == source_bytes
    assert transcriber.transcription_task.file_path == str(moved_path)
    assert transcriber.transcription_task.original_file_path == str(moved_path)


def test_folder_watch_transcript_follows_numbered_name(tmp_path, monkeypatch):
    """The transcript is named after the moved file, so with a file name
    template without the date the earlier transcript is kept too."""
    monkeypatch.setattr(
        "buzz.transcriber.transcriber.Settings.get_default_export_file_template",
        lambda _settings: "{{ input_file_name }}",
    )
    input_directory = tmp_path / "input"
    output_directory = tmp_path / "output"
    input_directory.mkdir()
    output_directory.mkdir()
    (output_directory / "audio.mp3").write_bytes(b"earlier recording")
    (output_directory / "audio.txt").write_text("earlier transcript", encoding="utf-8")

    transcriber = make_folder_watch_transcriber(input_directory, output_directory)
    transcriber.transcription_task.file_transcription_options.output_formats = {
        OutputFormat.TXT
    }
    monkeypatch.setattr(
        transcriber, "transcribe", lambda: [Segment(0, 1000, "new transcript")]
    )

    transcriber.run()

    assert sorted(os.listdir(output_directory)) == [
        "audio (1).mp3",
        "audio (1).txt",
        "audio.mp3",
        "audio.txt",
    ]
    assert (output_directory / "audio.mp3").read_bytes() == b"earlier recording"
    earlier_transcript = (output_directory / "audio.txt").read_text(encoding="utf-8")
    assert earlier_transcript == "earlier transcript"
    new_transcript = (output_directory / "audio (1).txt").read_text(encoding="utf-8")
    assert new_transcript.strip() == "new transcript"


def test_folder_watch_delete_removes_source_file(tmp_path):
    """With deletion enabled the audio is gone, and so is playback."""
    input_directory = tmp_path / "input"
    output_directory = tmp_path / "output"
    input_directory.mkdir()
    output_directory.mkdir()

    transcriber = make_folder_watch_transcriber(
        input_directory, output_directory, delete_source_file=True
    )
    source_path = transcriber.transcription_task.file_path

    transcriber.run()

    assert not os.path.exists(source_path)
    assert not (output_directory / "audio.mp3").exists()

    player = AudioFilePlayer(source_path)
    try:
        assert not player.ready
    finally:
        player.close()


def make_exporting_transcriber(monkeypatch, output_directory: Path):
    monkeypatch.setattr(
        "buzz.transcriber.transcriber.Settings.get_default_export_file_template",
        lambda _settings: "{{ input_file_name }}",
    )
    transcriber = ConcreteFileTranscriber(
        FileTranscriptionTask(
            transcription_options=TranscriptionOptions(),
            file_transcription_options=FileTranscriptionOptions(
                output_formats=[OutputFormat.SRT, OutputFormat.TXT]
            ),
            model_path="",
            file_path=test_audio_path,
            output_directory=str(output_directory),
        )
    )
    monkeypatch.setattr(
        transcriber, "transcribe", lambda: [Segment(0, 1000, "transcript")]
    )
    return transcriber


def test_failed_export_keeps_transcription_and_other_formats(
    tmp_path, monkeypatch, caplog
):
    """run() is a slot, so PyQt aborts the app on an exception that leaves it,
    and the finished transcription is lost."""
    transcriber = make_exporting_transcriber(monkeypatch, tmp_path)
    completed = Mock()
    transcriber.completed.connect(completed)
    # A folder with the name of the SRT file, so that file can't be written
    (tmp_path / "whisper-french.srt").mkdir()

    transcriber.run()

    completed.assert_called_once_with([Segment(0, 1000, "transcript")])
    transcript = (tmp_path / "whisper-french.txt").read_text(encoding="utf-8")
    assert transcript.strip() == "transcript"
    assert "Failed to export transcription" in caplog.text


def test_segment_without_text_keeps_transcription(tmp_path, monkeypatch):
    """An exception here would leave the run() slot, and PyQt would abort the app."""
    transcriber = make_exporting_transcriber(monkeypatch, tmp_path)
    monkeypatch.setattr(
        transcriber,
        "transcribe",
        lambda: [Segment(0, 1000, None), Segment(1000, 2000, " transcript")],
    )
    completed = Mock()
    transcriber.completed.connect(completed)

    transcriber.run()

    completed.assert_called_once_with(
        [Segment(0, 1000, ""), Segment(1000, 2000, "transcript")]
    )
    transcript = (tmp_path / "whisper-french.txt").read_text(encoding="utf-8")
    assert transcript.strip() == "transcript"


def test_export_creates_missing_output_directory(tmp_path, monkeypatch):
    """As in ``buzz add --srt --output-directory ./subtitles``, before the
    folder exists."""
    output_directory = tmp_path / "subtitles"

    make_exporting_transcriber(monkeypatch, output_directory).run()

    assert sorted(os.listdir(output_directory)) == [
        "whisper-french.srt",
        "whisper-french.txt",
    ]


def test_export_keeps_speech_at_the_end_of_a_file_name(tmp_path, monkeypatch):
    """Two different files, so neither transcript may replace the other."""
    for file_name in ["wedding.mp4", "wedding_speech.mp4"]:
        transcriber = make_exporting_transcriber(monkeypatch, tmp_path)
        transcriber.transcription_task.file_path = str(tmp_path / file_name)
        monkeypatch.setattr(
            transcriber,
            "transcribe",
            lambda text=file_name: [Segment(0, 1000, text)],
        )
        transcriber.run()

    assert sorted(os.listdir(tmp_path)) == [
        "wedding.srt",
        "wedding.txt",
        "wedding_speech.srt",
        "wedding_speech.txt",
    ]
    for stem in ["wedding", "wedding_speech"]:
        transcript = (tmp_path / f"{stem}.txt").read_text(encoding="utf-8")
        assert transcript.strip() == f"{stem}.mp4"


@pytest.mark.parametrize("stem", ["wedding", "wedding_speech"])
def test_export_after_speech_extraction_is_named_after_the_original_file(
    tmp_path, monkeypatch, stem
):
    transcriber = make_exporting_transcriber(monkeypatch, tmp_path)
    # As FileTranscriberQueueWorker leaves the task after extracting speech
    transcriber.transcription_task.original_file_path = str(tmp_path / f"{stem}.mp4")
    transcriber.transcription_task.file_path = str(tmp_path / f"{stem}_speech.mp3")

    transcriber.run()

    assert sorted(os.listdir(tmp_path)) == [f"{stem}.srt", f"{stem}.txt"]
