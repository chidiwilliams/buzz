import pytest

from buzz.ffmpeg_utils import audio_stream_duration


def test_na_stream_duration_falls_back_to_audio_only_container_duration():
    info = {
        "streams": [{"codec_type": "audio", "duration": "N/A"}],
        "format": {"duration": "3.5"},
    }
    assert audio_stream_duration(info) == 3.5


def test_na_stream_and_container_duration_returns_zero():
    info = {
        "streams": [{"codec_type": "audio", "duration": "N/A"}],
        "format": {"duration": "N/A"},
    }
    assert audio_stream_duration(info) == 0


def test_na_stream_duration_beside_video_returns_zero():
    info = {
        "streams": [
            {"codec_type": "video", "duration": "60.0"},
            {"codec_type": "audio", "duration": "N/A"},
        ],
        "format": {"duration": "60.0"},
    }
    assert audio_stream_duration(info) == 0


@pytest.mark.parametrize("bad", ["N/A", "nan", "inf", "-5.0"])
def test_non_finite_or_negative_durations_are_ignored(bad):
    info = {
        "streams": [{"codec_type": "audio", "duration": bad}],
        "format": {"duration": bad},
    }
    assert audio_stream_duration(info) == 0


@pytest.mark.parametrize("tag", ["00:00:nan", "00:00:inf", "00:00:1e999"])
def test_non_finite_duration_tag_falls_back_to_the_stream_duration(tag):
    info = {
        "streams": [
            {"codec_type": "audio", "duration": "2.5", "tags": {"DURATION": tag}}
        ],
    }
    assert audio_stream_duration(info) == 2.5
