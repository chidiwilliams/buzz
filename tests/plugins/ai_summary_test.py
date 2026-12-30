import logging

import openai

from buzz.plugins.ai_summary import plugin as ai_summary
from buzz.plugins.base import PluginContext
from buzz.transcriber.transcriber import Segment


class _Message:
    content = "A short summary."


class _Choice:
    message = _Message()


class _Completion:
    choices = [_Choice()]


class _FakeClient:
    def __init__(self, *args, **kwargs):
        self.chat = self

    @property
    def completions(self):
        return self

    def create(self, *args, **kwargs):
        return _Completion()


def test_summary_file_is_named_after_source_with_extract_speech(tmp_path, monkeypatch):
    monkeypatch.setattr(openai, "OpenAI", _FakeClient)

    class _Task:
        # "Extract speech" points file_path at the temporary speech file
        file_path = str(tmp_path / "interview_speech.mp3")
        original_file_path = str(tmp_path / "interview.mp3")

    context = PluginContext(
        config={
            "api_key": "key",
            "save_to_notes": False,
            "save_to_file": True,
            "output_folder": "",
        },
        transcription_service=None,
        settings=None,
        logger=logging.getLogger("test"),
    )

    ai_summary.AISummaryPlugin().on_complete(
        "tid", _Task(), [Segment(0, 1, "hello world")], context
    )

    assert sorted(p.name for p in tmp_path.iterdir()) == ["interview.summary.txt"]
    assert (tmp_path / "interview.summary.txt").read_text(encoding="utf-8") == "A short summary."


def test_summary_files_of_url_imports_are_named_after_their_title(tmp_path, monkeypatch):
    monkeypatch.setattr(openai, "OpenAI", _FakeClient)

    context = PluginContext(
        config={
            "api_key": "key",
            "save_to_notes": False,
            "save_to_file": True,
            "output_folder": str(tmp_path),
        },
        transcription_service=None,
        settings=None,
        logger=logging.getLogger("test"),
    )

    for title in ("First talk", "What's next?"):

        class _Task:
            # Every URL download is saved as "audio.wav" in a folder of its own
            file_path = "/tmp/download/audio.wav"
            original_file_path = None
            display_name = title

        ai_summary.AISummaryPlugin().on_complete(
            "tid", _Task(), [Segment(0, 1, "hello world")], context
        )

    assert sorted(p.name for p in tmp_path.iterdir()) == [
        "First talk.summary.txt",
        "What's next_.summary.txt",
    ]
