import pathlib
import uuid

import pytest

from buzz import metadata_cache
from buzz.model_loader import TranscriptionModel
from buzz.transcriber.file_transcriber import write_output, to_timestamp
from buzz.transcriber.transcriber import (
    get_output_file_path,
    OutputFormat,
    Segment,
    Task,
    get_extracted_speech_ending,
    get_paragraph_split_time,
    join_words,
    segment_separator,
    strip_segments,
)


class TestToTimestamp:
    def test_to_timestamp(self):
        assert to_timestamp(0) == "00:00:00.000"
        assert to_timestamp(123456789) == "34:17:36.789"


def test_url_output_path_uses_safe_display_name(tmp_path):
    title = "中文 | test?."

    output_path = get_output_file_path(
        file_path=str(tmp_path / "audio.wav"),
        task=Task.TRANSCRIBE,
        language=None,
        model=TranscriptionModel(),
        output_format=OutputFormat.SRT,
        export_file_name_template="{{ input_file_name }}",
        display_name=title,
    )

    assert title == "中文 | test?."
    assert pathlib.Path(output_path).name == "中文 _ test_#.srt"


def test_output_path_of_a_long_title_can_be_written(tmp_path):
    output_path = get_output_file_path(
        file_path=str(tmp_path / "audio.wav"),
        task=Task.TRANSCRIBE,
        language="ja",
        model=TranscriptionModel(),
        output_format=OutputFormat.TXT,
        # The default template
        export_file_name_template="{{ input_file_name }} ({{ task }}d on {{ date_time }})",
        # 100 characters, YouTube's limit, are 300 bytes here. Linux allows 255.
        display_name="\u8a71" * 100,
    )

    write_output(output_path, [Segment(0, 1, "text")], OutputFormat.TXT)

    assert pathlib.Path(output_path).name.startswith("\u8a71" * 66 + " (transcribed on ")


@pytest.mark.parametrize(
    "output_format,output_text",
    [
        (OutputFormat.TXT, "Bien venue dans "),
        (
            OutputFormat.SRT,
            "1\n00:00:00,040 --> 00:00:00,299\nBien\n\n2\n00:00:00,299 --> 00:00:00,329\nvenue dans\n\n",
        ),
        (
            OutputFormat.VTT,
            "WEBVTT\n\n00:00:00.040 --> 00:00:00.299\nBien\n\n00:00:00.299 --> 00:00:00.329\nvenue dans\n\n",
        ),
    ],
)
def test_write_output(
    tmp_path: pathlib.Path, output_format: OutputFormat, output_text: str
):
    output_file_path = tmp_path / "whisper.txt"
    segments = [Segment(40, 299, "Bien"), Segment(299, 329, "venue dans")]

    write_output(
        path=str(output_file_path), segments=segments, output_format=output_format
    )

    with open(output_file_path, encoding="utf-8") as output_file:
        assert output_text == output_file.read()


@pytest.mark.parametrize(
    "output_format,expected",
    [
        (OutputFormat.TXT, "Alex: First\n\nSecond\n  \nThird\nFourth "),
        (
            OutputFormat.SRT,
            "1\n00:00:00,000 --> 00:00:02,000\nAlex: First\nSecond\nThird\nFourth\n\n",
        ),
        (
            OutputFormat.VTT,
            "WEBVTT\n\n00:00:00.000 --> 00:00:02.000\nAlex: First\nSecond\nThird\nFourth\n\n",
        ),
    ],
)
def test_write_output_keeps_multiline_subtitles_together(
    tmp_path, output_format, expected
):
    path = tmp_path / f"translation.{output_format.value}"
    segment = Segment(
        0,
        2000,
        "Original",
        translation="First\n\nSecond\n  \nThird\nFourth",
        speaker="Alex",
    )

    write_output(str(path), [segment], output_format, segment_key="translation")

    assert path.read_text(encoding="utf-8") == expected


@pytest.mark.parametrize(
    "fmt, payload",
    [
        (OutputFormat.VTT, "A --&gt; B; literal --&amp;gt;"),
        (OutputFormat.SRT, "A --> B; literal --&gt;"),
        (OutputFormat.TXT, "A --> B; literal --&gt;"),
    ],
)
def test_write_output_keeps_timing_arrows_in_caption_text(tmp_path, fmt, payload):
    path = tmp_path / f"lecture.{fmt.value}"
    segments = [
        Segment(0, 1000, "A --> B; literal --&gt;", speaker="Alex"),
        Segment(2000, 3000, "Done"),
    ]

    write_output(str(path), segments, fmt)

    result = path.read_text(encoding="utf-8")
    assert f"Alex: {payload}" in result
    assert "Done" in result
    if fmt == OutputFormat.VTT:
        assert result.count(" --> ") == 2  # only the timing lines


@pytest.mark.parametrize("language", ["zh", "yue", "ja", "th", "lo", "km", "my"])
def test_segment_separator_is_empty_for_words_of_non_space_languages(language):
    assert segment_separator(language, Task.TRANSCRIBE, True) == ""
    # Database values
    assert segment_separator(language, "transcribe", 1) == ""


@pytest.mark.parametrize(
    "language,task,word_level_timings",
    [
        ("en", Task.TRANSCRIBE, True),
        ("ko", Task.TRANSCRIBE, True),
        (None, Task.TRANSCRIBE, True),
        # Translations are in English
        ("yue", Task.TRANSLATE, True),
        ("yue", "translate", 1),
        # Whole sentences
        ("yue", Task.TRANSCRIBE, False),
        ("yue", "transcribe", None),
    ],
)
def test_segment_separator_is_a_space_otherwise(language, task, word_level_timings):
    assert segment_separator(language, task, word_level_timings) == " "


@pytest.mark.parametrize(
    "language,task,detected,expected",
    [
        (None, Task.TRANSCRIBE, "ja", ""),
        ("", "transcribe", "ja", ""),
        (None, Task.TRANSCRIBE, "ko", " "),
        # Translations are in English
        (None, Task.TRANSLATE, "ja", " "),
        # A chosen language wins
        ("en", Task.TRANSCRIBE, "ja", " "),
    ],
)
def test_segment_separator_uses_the_detected_language(
    metadata_dir, language, task, detected, expected
):
    transcription_id = uuid.uuid4()
    metadata_cache.save_metadata(
        transcription_id, metadata_cache.FASTER_WHISPER, {"info": {"language": detected}}
    )

    assert segment_separator(language, task, True, transcription_id) == expected
    assert segment_separator(language, task, False, transcription_id) == " "


@pytest.mark.parametrize(
    "texts,separator,expected",
    [
        # A space before a word goes after the previous one
        (["用", " machine", " learning", "，"], "", ["用 ", "machine ", "learning", "，"]),
        ([" OK", " ", "好"], "", ["OK ", "", "好"]),
        # whisper.cpp's characters come with it there already
        (["a ", "b", "好"], "", ["a ", "b", "好"]),
        ([" machine", " learning "], " ", ["machine", "learning"]),
    ],
)
def test_strip_segments_keeps_spaces_that_nothing_else_adds(texts, separator, expected):
    segments = [Segment(0, 100, text) for text in texts]

    strip_segments(segments, separator)

    assert [segment.text for segment in segments] == expected


@pytest.mark.parametrize(
    "texts,separator,expected",
    [
        (["用 ", "AI ", "学", "。 ", "OK"], "", ["用", " AI", " 学", "。", " OK"]),
        (["Hello", "world."], " ", ["Hello ", "world. "]),
        ([], "", []),
    ],
)
def test_join_words(texts, separator, expected):
    assert join_words(texts, separator) == expected


@pytest.mark.parametrize(
    "value,expected",
    [(None, 2000), ("5000", 5000), ("", 2000), ("abc", 2000), ("2.5", 2000)],
)
def test_get_paragraph_split_time(monkeypatch, value, expected):
    if value is None:
        monkeypatch.delenv("BUZZ_PARAGRAPH_SPLIT_TIME", raising=False)
    else:
        monkeypatch.setenv("BUZZ_PARAGRAPH_SPLIT_TIME", value)

    assert get_paragraph_split_time() == expected


@pytest.mark.parametrize(
    "value, expected",
    [
        (None, "_buzz_speech.mp3"),
        ("_vocals", "_vocals.mp3"),
        # An empty suffix would make Buzz overwrite and delete the source file
        ("", "_buzz_speech.mp3"),
        (" ", "_buzz_speech.mp3"),
        ("/../talk", "_buzz_speech.mp3"),
    ],
)
def test_get_extracted_speech_ending(monkeypatch, value, expected):
    if value is None:
        monkeypatch.delenv("BUZZ_EXTRACTED_SPEECH_SUFFIX", raising=False)
    else:
        monkeypatch.setenv("BUZZ_EXTRACTED_SPEECH_SUFFIX", value)

    assert get_extracted_speech_ending() == expected


def test_write_output_ignores_invalid_paragraph_split_time(tmp_path, monkeypatch):
    monkeypatch.setenv("BUZZ_PARAGRAPH_SPLIT_TIME", "abc")
    path = tmp_path / "out.txt"
    segments = [Segment(0, 1000, "First"), Segment(3000, 4000, "Second")]

    write_output(str(path), segments, OutputFormat.TXT)

    assert path.read_text(encoding="utf-8") == "First \n\nSecond "


def test_write_output_keeps_the_space_after_a_word(tmp_path):
    segments = [Segment(0, 100, "用 "), Segment(100, 200, "AI "), Segment(200, 300, "学")]

    write_output(str(tmp_path / "out.txt"), segments, OutputFormat.TXT, separator="")
    write_output(str(tmp_path / "out.srt"), segments, OutputFormat.SRT, separator="")

    assert (tmp_path / "out.txt").read_text(encoding="utf-8") == "用 AI 学"
    assert "\nAI\n" in (tmp_path / "out.srt").read_text(encoding="utf-8")


def test_write_output_joins_text_with_separator(tmp_path):
    path = tmp_path / "out.txt"
    segments = [Segment(0, 100, "今"), Segment(100, 200, "日"), Segment(5000, 5100, "好")]

    write_output(str(path), segments, OutputFormat.TXT, separator="")

    assert path.read_text(encoding="utf-8") == "今日\n\n好"


def test_write_output_keeps_space_before_speaker_labels(tmp_path):
    path = tmp_path / "out.txt"
    segments = [Segment(0, 100, "今日", speaker="A"), Segment(100, 200, "好", speaker="B")]

    write_output(str(path), segments, OutputFormat.TXT, separator="")

    assert path.read_text(encoding="utf-8") == "A: 今日 B: 好 "


@pytest.mark.parametrize(
    "output_format,expected",
    [
        (OutputFormat.TXT, "Hello Alice: World "),
        (
            OutputFormat.SRT,
            "1\n00:00:00,000 --> 00:00:01,000\nHello\n\n2\n00:00:01,000 --> 00:00:02,000\nAlice: World\n\n",
        ),
        (
            OutputFormat.VTT,
            "WEBVTT\n\n00:00:00.000 --> 00:00:01.000\nHello\n\n00:00:01.000 --> 00:00:02.000\nAlice: World\n\n",
        ),
    ],
)
def test_write_output_handles_none_speaker(tmp_path, output_format, expected):
    path = tmp_path / f"out.{output_format.value}"
    segments = [
        Segment(0, 1000, "Hello", speaker=None),
        Segment(1000, 2000, "World", speaker="Alice"),
    ]

    write_output(str(path), segments, output_format)

    assert path.read_text(encoding="utf-8") == expected


def test_write_output_keeps_empty_separator_when_speakers_are_none(tmp_path):
    path = tmp_path / "out.txt"
    segments = [
        Segment(0, 100, "今", speaker=None),
        Segment(100, 200, "日", speaker=None),
    ]

    write_output(str(path), segments, OutputFormat.TXT, separator="")

    assert path.read_text(encoding="utf-8") == "今日"


@pytest.mark.parametrize(
    "output_format,expected",
    [
        (OutputFormat.TXT, " "),
        (OutputFormat.SRT, "1\n00:00:00,000 --> 00:00:01,000\n\n\n"),
        (OutputFormat.VTT, "WEBVTT\n\n00:00:00.000 --> 00:00:01.000\n\n\n"),
    ],
)
def test_write_output_handles_none_segment_content(tmp_path, output_format, expected):
    path = tmp_path / f"translation.{output_format.value}"
    segments = [Segment(0, 1000, "Hello", translation=None, speaker=None)]

    write_output(str(path), segments, output_format, segment_key="translation")

    assert path.read_text(encoding="utf-8") == expected
