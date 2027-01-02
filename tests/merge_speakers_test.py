"""Merging word-level segments keeps the speakers, both with the Merge button of
the resizer and with the automatic resizer plugin. stable-ts runs for real here."""

import logging
import uuid
from unittest.mock import MagicMock

import numpy as np
import pytest

from buzz import whisper_audio
from buzz.db.entity.transcription import Transcription
from buzz.db.entity.transcription_segment import TranscriptionSegment
from buzz.model_loader import ModelType, WhisperModelSize
from buzz.plugins.base import PluginContext
from buzz.plugins.transcript_resizer.plugin import TranscriptResizerPlugin
from buzz.transcriber.transcriber import Task
from buzz.widgets.transcription_viewer.transcription_resizer_widget import (
    TranscriptionWorker,
)
from tests.audio import test_audio_path


@pytest.fixture(params=["merge button", "automatic resizer"])
def merge(
    request,
    monkeypatch,
    transcription_dao,
    transcription_segment_dao,
    transcription_service,
):
    """Save words as (speaker, text, start, end) and return the merged segments."""
    monkeypatch.setattr(
        whisper_audio, "load_audio", lambda *_args: np.zeros(16000, dtype=np.float32)
    )

    def run(words, language="en"):
        id = uuid.uuid4()
        transcription_dao.insert(
            Transcription(
                id=str(id),
                status="completed",
                file=test_audio_path,
                language=language,
                task=Task.TRANSCRIBE.value,
                model_type=ModelType.WHISPER.value,
                whisper_model_size=WhisperModelSize.TINY.value,
                word_level_timings=1,
            )
        )
        for speaker, text, start, end in words:
            transcription_segment_dao.insert(
                TranscriptionSegment(start, end, text, "", str(id), speaker=speaker)
            )

        plugin = TranscriptResizerPlugin()
        if request.param == "merge button":
            segments = TranscriptionWorker(
                transcription_dao.find_by_id(str(id)),
                None,
                transcription_service,
                plugin._build_regroup_string({}),
            ).merge()
        else:
            task = MagicMock(file_path=test_audio_path, original_file_path=None)
            task.transcription_options.word_level_timings = True
            task.transcription_options.language = language
            task.transcription_options.task = Task.TRANSCRIBE
            plugin.on_complete(
                id,
                task,
                [],
                PluginContext(
                    config={},
                    transcription_service=transcription_service,
                    settings=None,
                    logger=logging.getLogger("test"),
                ),
            )
            segments = transcription_service.get_transcription_segments(id)

        return [(segment.speaker or "", segment.text.strip()) for segment in segments]

    return run


def _words(*turns, pause=50):
    """Words of 250 ms, with ``pause`` ms between the turns of (speaker, text)."""
    words = []
    start = 0
    for speaker, text in turns:
        for word in text.split():
            words.append((speaker, word, start, start + 250))
            start += 250
        start += pause
    return words


def test_merge_keeps_speakers_apart(merge):
    # No punctuation and only a short pause where the speaker changes
    assert merge(
        _words(("Anna", "did you see it"), ("Ben", "yes I did"), ("Anna", "me too."))
    ) == [("Anna", "did you see it"), ("Ben", "yes I did"), ("Anna", "me too.")]


def test_merge_keeps_speaker_of_split_sentence(merge):
    text = "this is a fairly long sentence that does not fit into a single subtitle"

    segments = merge(_words(("Anna", text), ("Ben", "right.")))

    assert len(segments) > 2
    assert {speaker for speaker, _ in segments[:-1]} == {"Anna"}
    assert " ".join(text for _, text in segments[:-1]) == text
    assert segments[-1] == ("Ben", "right.")


def test_merge_keeps_speakers_of_language_without_spaces(merge):
    words = [("Anna", "今", 0, 100), ("Anna", "日", 100, 200), ("Ben", "好", 200, 300)]

    assert merge(words, language="zh") == [("Anna", "今日"), ("Ben", "好")]


@pytest.mark.parametrize("speaker", ["", "Anna"])
def test_merge_joins_words_of_one_speaker(merge, speaker):
    assert merge(_words((speaker, "so we"), (speaker, "can go."))) == [
        (speaker, "so we can go.")
    ]
