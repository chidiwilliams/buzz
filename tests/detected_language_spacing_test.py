"""From an engine's words to every text Buzz makes of them, with the language
left on detection or chosen."""
import json
import logging
import wave
import zipfile
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from xml.etree import ElementTree

import pytest

from buzz.model_loader import ModelType, TranscriptionModel, WhisperModelSize
from buzz.plugins.base import PluginContext
from buzz.plugins.export_docx.plugin import ExportDocxPlugin
from buzz.plugins.reexport_after_editing.plugin import ReexportAfterEditingPlugin
from buzz.plugins.transcript_resizer.plugin import TranscriptResizerPlugin
from buzz.transcriber.file_transcriber import FileTranscriber
from buzz.transcriber.transcriber import (
    FileTranscriptionOptions,
    FileTranscriptionTask,
    OutputFormat,
    Task,
    TranscriptionOptions,
    segment_separator,
)
from buzz.transcriber.whisper_cpp import WhisperCpp
from buzz.transcriber.whisper_file_transcriber import WhisperFileTranscriber
from buzz.widgets.transcription_viewer.export_transcription_menu import (
    ExportTranscriptionMenu,
)
from buzz.widgets.transcription_viewer.transcription_resizer_widget import (
    TranscriptionWorker,
)
from buzz.widgets.transcription_viewer.transcription_viewer_widget import (
    TranscriptionViewerWidget,
    ViewMode,
)

# Detected language, whisper-cli tokens and the text they make. The second
# character of 门铃 is split across two tokens, as whisper-cli does.
CHINESE = ("zh", ["他", "制作", "了", "一个", "Wi", "Fi", "门", b"\xe9\x93", b"\x83", "。"], "他制作了一个WiFi门铃。")
JAPANESE = ("ja", ["1", "9", "7", "8", "年", "の", "CE", "P", "です", "！"], "1978年のCEPです！")
KOREAN = ("ko", [" 스키", " 여행", "은", " 좋", "다", "."], "스키 여행은 좋다.")
ENGLISH = ("en", [" It", " is", " good", "."], "It is good.")

# English inside them has spaces, and Thai has them between phrases
MIXED = [
    ("zh", ["这个", "API", "的", "response", " time", "是", "1", ".", "5", "秒", "。", " Thank", " you", "!"],
     "这个API的response time是1.5秒。 Thank you!"),
    ("ja", ["昨日", " New", " York", " で", "「", "Let", "'s", " go", "」", "と", "言", "った", "。"],
     "昨日 New York で「Let's go」と言った。"),
    ("th", ["เรา", "ใช้", " machine", " learning", " ครับ"], "เราใช้ machine learning ครับ"),
]


class FakeModelTranscriber(FileTranscriber):
    """Runs an engine's own code with a model that only returns the tokens."""

    tokens = []
    detected = ""

    def transcribe(self):
        model_type = self.transcription_task.transcription_options.model.model_type
        if model_type == ModelType.WHISPER_CPP:
            return self._whisper_cpp()

        words = [
            SimpleNamespace(word=token, start=i / 10, end=i / 10 + 0.1)
            for i, token in enumerate(self.tokens)
        ]
        segments = [SimpleNamespace(words=words)]
        if model_type == ModelType.FASTER_WHISPER:
            info = SimpleNamespace(language=self.detected)
            with patch("faster_whisper.WhisperModel"), \
                 patch("faster_whisper.BatchedInferencePipeline") as pipeline:
                pipeline.return_value.transcribe.return_value = (segments, info)
                return WhisperFileTranscriber.transcribe_faster_whisper(self.transcription_task)
        result = SimpleNamespace(segments=segments, to_dict=lambda: {"language": self.detected})
        with patch("stable_whisper.modify_model"), patch("whisper.load_model") as load_model:
            load_model.return_value.transcribe.return_value = result
            return WhisperFileTranscriber.transcribe_openai_whisper(self.transcription_task)

    def _whisper_cpp(self):
        tokens = [
            {
                "text": (token if isinstance(token, bytes) else token.encode()).decode("latin-1"),
                "offsets": {"from": i * 100, "to": i * 100 + 100},
            }
            for i, token in enumerate(self.tokens)
        ]
        result = {
            "result": {"language": self.detected},
            "transcription": [
                {"offsets": {"from": 0, "to": len(tokens) * 100}, "text": "", "tokens": tokens}
            ],
        }

        def run(cmd):
            path = cmd[cmd.index("-f") + 1] + ".json"
            with open(path, "w", encoding="latin-1") as file:
                json.dump(result, file, ensure_ascii=False)
            return 0, ""

        with patch.object(WhisperCpp, "_run_whisper", side_effect=run):
            return WhisperCpp.transcribe(self.transcription_task)


@pytest.fixture
def transcribe(tmp_path, metadata_dir, transcription_service, monkeypatch):
    """Transcribe with word-level timings and save the result like Buzz does."""

    def run(transcript, language=None, task_type=Task.TRANSCRIBE, model_type=ModelType.WHISPER_CPP):
        audio = tmp_path / "talk.wav"
        with wave.open(str(audio), "wb") as file:
            file.setparams((1, 2, 16000, 0, "NONE", ""))
            file.writeframes(bytes(2 * 16000 * 2))
        task = FileTranscriptionTask(
            file_path=str(audio),
            original_file_path=str(audio),
            model_path="model",
            transcription_options=TranscriptionOptions(
                language=language,
                task=task_type,
                word_level_timings=True,
                model=TranscriptionModel(
                    model_type=model_type, whisper_model_size=WhisperModelSize.TINY
                ),
            ),
            file_transcription_options=FileTranscriptionOptions(
                file_paths=[str(audio)], output_formats={OutputFormat.TXT}
            ),
        )
        monkeypatch.setattr(FakeModelTranscriber, "detected", transcript[0])
        monkeypatch.setattr(FakeModelTranscriber, "tokens", transcript[1])
        transcription_service.create_transcription(task)
        completed = []
        transcriber = FakeModelTranscriber(task)
        transcriber.completed.connect(completed.extend)
        transcriber.run()
        transcription_service.update_transcription_as_completed(task.uid, completed)
        return task

    return run


def _context(service, **config):
    return PluginContext(
        config=config, transcription_service=service, settings=None, logger=logging.getLogger("test")
    )


def _docx_text(path):
    with zipfile.ZipFile(path) as docx:
        paragraphs = ElementTree.fromstring(docx.read("word/document.xml")).iter()
        return "".join(element.text or "" for element in paragraphs)


@pytest.fixture
def texts(qtbot, tmp_path, transcription_service, shortcuts):
    """Every running text Buzz makes of a transcription, by where it goes."""

    def make(task):
        transcription = transcription_service.get_transcription(task.uid)
        made = {"automatic export": next(tmp_path.glob("talk*.txt")).read_text("utf-8")}

        viewer = TranscriptionViewerWidget(transcription, transcription_service, shortcuts)
        qtbot.add_widget(viewer)
        viewer.view_mode = ViewMode.TEXT
        viewer.reset_view()
        made["text view"] = viewer.text_display_box.toPlainText()
        viewer.close()

        menu = ExportTranscriptionMenu(transcription, transcription_service, False, MagicMock())
        qtbot.add_widget(menu)
        exported = tmp_path / "menu.out"
        with patch("PyQt6.QtWidgets.QFileDialog.getSaveFileName", return_value=(str(exported), "")):
            menu.actions()[0].trigger()
        made["export menu"] = exported.read_text("utf-8")

        ReexportAfterEditingPlugin().on_viewer_closed(
            transcription, True, _context(transcription_service, file_name="reexport")
        )
        made["re-export"] = (tmp_path / "reexport.txt").read_text("utf-8")

        folder = tmp_path / "docx"
        ExportDocxPlugin().on_complete(
            task.uid, task, [], _context(transcription_service, output_folder=str(folder))
        )
        made["DOCX"] = _docx_text(folder / "talk.docx").removeprefix("talk")

        worker = TranscriptionWorker(transcription, None, transcription_service, "")
        made["resizer dialog"] = "".join(s["text"] for s in worker.get_transcript(None)["segments"])

        # Replaces the segments, so it goes last
        TranscriptResizerPlugin().on_complete(task.uid, task, [], _context(transcription_service))
        segments = transcription_service.get_transcription_segments(task.uid)
        made["automatic resizer"] = "".join(segment.text for segment in segments)
        return {name: text.strip() for name, text in made.items()}

    return make


@pytest.mark.parametrize("transcript", [CHINESE, JAPANESE, KOREAN, ENGLISH], ids=lambda t: t[0])
@pytest.mark.parametrize("chosen", [False, True], ids=["detected", "chosen"])
def test_words_are_joined_as_the_language_is_written(transcribe, texts, transcript, chosen):
    language, _, expected = transcript

    made = texts(transcribe(transcript, language=language if chosen else None))

    assert made == dict.fromkeys(made, expected)


@pytest.mark.parametrize("transcript", MIXED, ids=lambda t: t[0])
@pytest.mark.parametrize("chosen", [False, True], ids=["detected", "chosen"])
@pytest.mark.parametrize(
    "model_type", [ModelType.WHISPER_CPP, ModelType.FASTER_WHISPER, ModelType.WHISPER]
)
def test_spaces_in_a_language_without_them_are_kept(
    transcribe, texts, transcript, chosen, model_type
):
    language, _, expected = transcript

    made = texts(
        transcribe(transcript, language=language if chosen else None, model_type=model_type)
    )

    assert made == dict.fromkeys(made, expected)


def test_translation_of_detected_language_keeps_its_spaces(transcribe, texts):
    # whisper-cli reports the language of the audio, the text is in English
    made = texts(transcribe(("ja", ENGLISH[1], ""), task_type=Task.TRANSLATE))

    assert made == dict.fromkeys(made, "It is good.")


def test_resized_copy_keeps_the_detected_language(transcribe, transcription_service):
    task = transcribe(CHINESE)

    copy_id = transcription_service.copy_transcription_with_segments(task.uid, [])

    assert segment_separator(None, "transcribe", 1, copy_id) == ""
