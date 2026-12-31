from types import SimpleNamespace

from buzz.speaker_transcript import group_speaker_segments


def test_group_speaker_segments_omits_leading_separator_after_empty_segment():
    segments = [
        SimpleNamespace(speaker="Alice", text="   ", start_time=0, end_time=1000),
        SimpleNamespace(speaker="Alice", text="Hello", start_time=1200, end_time=2000),
        SimpleNamespace(speaker="Alice", text="world", start_time=2100, end_time=2600),
    ]

    groups, speaker_order = group_speaker_segments(segments)

    assert speaker_order == ["Alice"]
    assert len(groups) == 1
    assert groups[0].text == "Hello world"


def test_group_speaker_segments_omits_leading_newline_after_empty_segment_gap():
    segments = [
        SimpleNamespace(speaker="Alice", text="", start_time=0, end_time=500),
        SimpleNamespace(speaker="Alice", text="After gap", start_time=4000, end_time=5000),
    ]

    groups, speaker_order = group_speaker_segments(segments, paragraph_split_time=2000)

    assert speaker_order == ["Alice"]
    assert len(groups) == 1
    assert groups[0].text == "After gap"


def test_group_speaker_segments_joins_paragraphs_and_tracks_order():
    segments = [
        SimpleNamespace(speaker="Alice", text="First", start_time=0, end_time=1000),
        SimpleNamespace(speaker="Alice", text="Second", start_time=3500, end_time=4000),
        SimpleNamespace(speaker="Bob", text="Reply", start_time=4200, end_time=5000),
    ]

    groups, speaker_order = group_speaker_segments(segments, paragraph_split_time=2000)

    assert speaker_order == ["Alice", "Bob"]
    assert [g.text for g in groups] == ["First\nSecond", "Reply"]
