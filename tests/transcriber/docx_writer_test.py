import zipfile
from types import SimpleNamespace
from xml.etree import ElementTree

import pytest

from buzz.transcriber.docx_writer import write_plain_docx, write_speaker_docx


@pytest.mark.parametrize("writer", [write_plain_docx, write_speaker_docx])
def test_docx_preserves_readable_text_around_invalid_xml_characters(tmp_path, writer):
    path = tmp_path / "transcript.docx"
    segment = SimpleNamespace(
        text="Hello\x0bworld & <你好> 🎧",
        speaker="Speaker\x011",
        start_time=0,
        end_time=1000,
    )

    writer(str(path), "Part\x0c1", [segment], include_timestamps=False)

    with zipfile.ZipFile(path) as docx:
        document = ElementTree.fromstring(docx.read("word/document.xml"))
    text = "".join(document.itertext())
    assert "Part 1" in text
    assert "Hello world & <你好> 🎧" in text
    if writer is write_speaker_docx:
        assert "Speaker 1" in text


@pytest.mark.parametrize("writer", [write_plain_docx, write_speaker_docx])
@pytest.mark.parametrize("separator,expected", [("", "今日好"), (" ", "今 日 好")])
def test_docx_joins_segments_with_separator(tmp_path, writer, separator, expected):
    path = tmp_path / "transcript.docx"
    segments = [
        SimpleNamespace(text=text, speaker="A", start_time=i * 100, end_time=i * 100 + 100)
        for i, text in enumerate("今日好")
    ]

    writer(str(path), "Title", segments, include_timestamps=False, separator=separator)

    with zipfile.ZipFile(path) as docx:
        document = ElementTree.fromstring(docx.read("word/document.xml"))
    assert expected in "".join(document.itertext())


def test_plain_docx_uses_configured_paragraph_split_time(tmp_path, monkeypatch):
    monkeypatch.setenv("BUZZ_PARAGRAPH_SPLIT_TIME", "5000")
    path = tmp_path / "transcript.docx"
    segments = [
        SimpleNamespace(text="First", start_time=0, end_time=1000),
        SimpleNamespace(text="Second", start_time=3200, end_time=4000),
        SimpleNamespace(text="Third", start_time=9000, end_time=10000),
    ]

    write_plain_docx(str(path), "Title", segments, include_timestamps=False)

    with zipfile.ZipFile(path) as docx:
        document = ElementTree.fromstring(docx.read("word/document.xml"))
    paragraphs = ["".join(p.itertext()) for p in document.findall(".//{*}p")]
    assert paragraphs == ["Title", "First Second", "Third"]


@pytest.mark.parametrize("include_timestamps", [False, True])
def test_speaker_docx_uses_configured_paragraph_split_time(
    tmp_path, monkeypatch, include_timestamps
):
    monkeypatch.setenv("BUZZ_PARAGRAPH_SPLIT_TIME", "5000")
    path = tmp_path / "transcript.docx"
    segments = [
        SimpleNamespace(text="First", speaker="A", start_time=0, end_time=1000),
        SimpleNamespace(text="Second", speaker="A", start_time=3200, end_time=4000),
        SimpleNamespace(text="Third", speaker="A", start_time=9000, end_time=10000),
    ]

    write_speaker_docx(
        str(path), "Title", segments, include_timestamps=include_timestamps
    )

    with zipfile.ZipFile(path) as docx:
        document = ElementTree.fromstring(docx.read("word/document.xml"))
    # Gaps within a speaker's turn are line breaks inside one Word paragraph
    turn = document.findall(".//{*}p")[-1]
    assert [text.text for text in turn.findall(".//{*}t")] == ["First Second", "Third"]
    assert len(turn.findall(".//{*}br")) == 1
