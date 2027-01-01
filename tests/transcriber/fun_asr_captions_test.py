"""File captions from the text-only FunASR Nano decoder."""

from unittest.mock import MagicMock, patch

import numpy as np
import pytest
import torch

from buzz.transformers_whisper import TransformersTranscriber


RATE = 16_000


@pytest.fixture
def transcribe(monkeypatch):
    monkeypatch.setenv("BUZZ_FORCE_CPU", "true")
    transcriber = TransformersTranscriber.__new__(TransformersTranscriber)
    transcriber.model_id = "local"
    processor = MagicMock()
    processor.feature_extractor.sampling_rate = RATE
    inputs = {"input_ids": torch.tensor([[1, 2]])}
    processor.apply_transcription_request.return_value.to.return_value = inputs
    model = MagicMock()
    model.generate.return_value = torch.tensor([[1, 2, 3]])

    def run(samples, texts, *, live=False):
        processor.decode.side_effect = texts
        with (
            patch("buzz.transformers_whisper.load_audio_input", return_value=samples),
            patch("buzz.transformers_whisper.AutoProcessor.from_pretrained", return_value=processor),
            patch("buzz.transformers_whisper.AutoModelForSpeechSeq2Seq.from_pretrained", return_value=model),
        ):
            result = transcriber._transcribe_fun_asr(
                samples if live else "meeting.wav", "zh", "Buzz"
            )
        calls = processor.apply_transcription_request.call_args_list
        for call in calls:
            assert call.kwargs["language"] == "zh"
            assert call.kwargs["prompt"] == "Buzz"
        return result, [call.kwargs["audio"] for call in calls]

    return run


def two_phrases():
    gap = np.zeros(RATE, dtype=np.float32)
    speech = np.full(4 * RATE, 0.25, dtype=np.float32)
    return np.concatenate([gap, speech, gap, speech, gap])


def test_captions_do_not_span_the_pause(transcribe, capsys):
    samples = two_phrases()
    result, chunks = transcribe(samples, ["第一句", "第二句"])
    assert result["text"] == "第一句 第二句"
    assert result["segments"] == [
        {"text": "第一句", "start": 1.0, "end": 5.0, "translation": ""},
        {"text": "第二句", "start": 6.0, "end": 10.0, "translation": ""},
    ]
    np.testing.assert_array_equal(np.concatenate(chunks), samples)
    assert capsys.readouterr().err.splitlines()[-1] == "100%"


def test_microphone_chunk_is_already_segmented(transcribe):
    samples = two_phrases()
    result, chunks = transcribe(samples, ["一次录音"], live=True)
    assert len(chunks) == 1
    assert result["segments"][0]["end"] == 11.0


def test_keep_quiet_samples_and_the_last_partial_frame(transcribe):
    samples = np.full(31 * RATE + 17, 1e-5, dtype=np.float32)
    result, chunks = transcribe(samples, ["quiet"] * 10)
    assert len(chunks) > 1
    np.testing.assert_array_equal(np.concatenate(chunks), samples)
    assert result["segments"][-1]["end"] <= len(samples) / RATE


@pytest.mark.parametrize("length", [0, RATE * 35])
def test_silence_does_not_generate_captions(transcribe, length):
    result, chunks = transcribe(np.zeros(length, dtype=np.float32), [])
    assert result == {"text": "", "segments": []}
    assert chunks == []
