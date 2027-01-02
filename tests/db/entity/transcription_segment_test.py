from dataclasses import fields

import pytest

from buzz.db.entity.transcription_segment import TranscriptionSegment
from buzz.transcriber.transcriber import Segment


def _row(**kwargs):
    values = dict(
        start_time=100,
        end_time=1500,
        text="Hello.",
        translation="Hola.",
        transcription_id="tid",
        speaker="Žanis",
        metadata='[{"Note": "ok"}]',
    )
    values.update(kwargs)
    return TranscriptionSegment(**values)


def test_to_segment_copies_every_field():
    segment = _row().to_segment()

    assert segment == Segment(
        start=100,
        end=1500,
        text="Hello.",
        translation="Hola.",
        speaker="Žanis",
        metadata=[{"Note": "ok"}],
    )
    # A field added to Segment later must be copied too
    assert all(getattr(segment, field.name) for field in fields(Segment))


def test_to_segment_replaces_missing_values():
    row = _row(text=None, translation=None, speaker=None, metadata=None)

    assert row.to_segment() == Segment(start=100, end=1500, text="")


@pytest.mark.parametrize("metadata", ["", "null", "{oops", '{"Note": "ok"}'])
def test_to_segment_ignores_unusable_metadata(metadata):
    assert _row(metadata=metadata).to_segment().metadata == []
