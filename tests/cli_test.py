import os
import subprocess
import sys
from tempfile import mkdtemp

import pytest
from PyQt6.QtCore import QCommandLineParser, QUrl
from pytestqt.qtbot import QtBot

from buzz.cli import (
    CommandLineError,
    _add_transcription_tasks,
    _handle_add_command,
    parse_command_line,
)
from buzz.model_loader import TranscriptionModel
from buzz.transcriber.transcriber import TranscriptionOptions
from tests.audio import test_audio_path, test_multibyte_utf8_audio_path


def add_tasks(inputs, output_directory=""):
    tasks = []

    class App:
        def add_task(self, task, quit_on_complete):
            tasks.append(task)

    _add_transcription_tasks(
        App(), inputs, "", TranscriptionOptions(), set(), output_directory
    )
    return tasks


def test_relative_input_survives_working_directory_change(monkeypatch, tmp_path):
    monkeypatch.chdir(os.path.dirname(test_audio_path))
    url = "https://example.org/audio.mp3"
    inputs = [os.path.basename(test_audio_path), url]
    local, remote = add_tasks(inputs)

    monkeypatch.chdir(tmp_path)
    assert os.path.samefile(local.file_path, test_audio_path)
    assert local.file_transcription_options.file_paths == [local.file_path]
    assert remote.url == url
    assert remote.file_path is None


def test_file_url_input_is_stored_as_local_path(tmp_path):
    audio_path = tmp_path / "my audio ā.mp3"
    audio_path.touch()
    file_url = bytes(QUrl.fromLocalFile(str(audio_path)).toEncoded()).decode()
    assert "%20" in file_url

    [task] = add_tasks([file_url])

    assert os.path.samefile(task.file_path, audio_path)
    assert task.file_transcription_options.file_paths == [task.file_path]
    assert task.url is None


def test_relative_output_directory_is_stored_as_absolute(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)

    [task] = add_tasks([test_audio_path], "subtitles")
    assert task.output_directory == os.path.join(os.getcwd(), "subtitles")

    # No folder given means exporting next to the source file
    [task] = add_tasks([test_audio_path])
    assert task.output_directory is None


@pytest.mark.parametrize("raw_count", ["0", "-1", "-2"])
def test_add_command_rejects_non_positive_speaker_count(monkeypatch, raw_count):
    monkeypatch.setattr(
        "buzz.cli._resolve_model", lambda *args: ("", TranscriptionModel())
    )
    monkeypatch.setattr("buzz.cli._add_transcription_tasks", lambda *args, **kwargs: None)

    with pytest.raises(CommandLineError, match="--speaker-count must be at least 1"):
        _handle_add_command(
            ["buzz", "add", f"--speaker-count={raw_count}", test_audio_path],
            QCommandLineParser(),
        )


@pytest.mark.parametrize("raw_count", ["", "abc", "2.5"])
def test_add_command_rejects_non_integer_speaker_count(monkeypatch, raw_count):
    monkeypatch.setattr(
        "buzz.cli._resolve_model", lambda *args: ("", TranscriptionModel())
    )
    monkeypatch.setattr("buzz.cli._add_transcription_tasks", lambda *args, **kwargs: None)

    with pytest.raises(CommandLineError, match="--speaker-count must be an integer"):
        _handle_add_command(
            ["buzz", "add", f"--speaker-count={raw_count}", test_audio_path],
            QCommandLineParser(),
        )


def test_add_command_accepts_positive_speaker_count(monkeypatch):
    captured = {}
    monkeypatch.setattr(
        "buzz.cli._resolve_model", lambda *args: ("", TranscriptionModel())
    )

    def capture_tasks(*args, **kwargs):
        captured.update(kwargs)

    monkeypatch.setattr("buzz.cli._add_transcription_tasks", capture_tasks)

    _handle_add_command(
        ["buzz", "add", "--speaker-count=3", test_audio_path],
        QCommandLineParser(),
    )

    assert captured["identify_speakers"] is True
    assert captured["speaker_count"] == 3


# Starts Buzz with its settings, database, logs and cache in the folder given as
# the first argument, on every platform
RUN_BUZZ_IN_FOLDER = """
import sys
import platformdirs
from PyQt6.QtCore import QSettings

folder = sys.argv.pop(1)
for name in ("user_data_dir", "user_cache_dir", "user_log_dir"):
    setattr(platformdirs, name, lambda *args, **kwargs: folder)
QSettings.setDefaultFormat(QSettings.Format.IniFormat)
QSettings.setPath(QSettings.Format.IniFormat, QSettings.Scope.UserScope, folder)

from buzz.buzz import main
main()
"""


def test_exit_status_is_1_when_transcription_fails(tmp_path):
    # In a process of its own, as the exit status is the one of the program. The
    # API model type needs no model download, and no request is made as the file
    # is missing.
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            RUN_BUZZ_IN_FOLDER,
            str(tmp_path),
            "add",
            "--model-type",
            "openaiapi",
            "--openai-token",
            "token",
            "--hide-gui",
            str(tmp_path / "missing.mp3"),
        ],
        capture_output=True,
        timeout=120,
    )

    assert result.returncode == 1, result.stderr
    assert b"MainWindow closeEvent completed" in result.stdout
    assert (tmp_path / "Buzz.sqlite").exists()


class TestCLI:
    # A batch of more than one file also covers the single file case. The app
    # closes its database when the CLI run finishes, so only one CLI test can
    # run per pytest process.
    @pytest.mark.parametrize(
        "qapp_args",
        [
            pytest.param(
                [
                    "main.py",
                    "add",
                    "--task",
                    "transcribe",
                    "--model-size",
                    "tiny",
                    "--output-directory",
                    mkdtemp(),
                    "--txt",
                    test_audio_path,
                    test_multibyte_utf8_audio_path,
                ],
            )
        ],
        indirect=True,
    )
    def test_cli_multiple_files(self, qapp, qapp_args, qtbot: QtBot):
        """Every file in a batch must be transcribed, not just the first one.
        """
        output_directory = qapp_args[7]

        parse_command_line(qapp)

        def all_outputs_exist():
            outputs = [
                file for file in os.listdir(output_directory) if file.endswith(".txt")
            ]
            assert len(outputs) == 2

        qtbot.wait_until(all_outputs_exist, timeout=5 * 60 * 1000)
