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
