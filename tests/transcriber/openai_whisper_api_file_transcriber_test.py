import os
import subprocess
from unittest.mock import patch, Mock

import pytest

from buzz import metadata_cache
from buzz.transcriber.openai_whisper_api_file_transcriber import (
    OpenAIWhisperAPIFileTranscriber,
    append_segment,
)
from buzz.transcriber.transcriber import (
    FileTranscriptionTask,
    TranscriptionOptions,
    FileTranscriptionOptions,
    Segment,
    Task,
)

from openai.types.audio import (
    Transcription,
    TranscriptionVerbose,
    Translation,
    TranslationVerbose,
)


class TestAppendSegment:
    def test_valid_utf8(self):
        result = []
        success = append_segment(result, b"Hello world", 1000, 2000)
        assert success is True
        assert len(result) == 1
        assert result[0].start == 1000
        assert result[0].end == 2000
        assert result[0].text == "Hello world"

    def test_empty_bytes(self):
        result = []
        success = append_segment(result, b"", 100, 200)
        assert success is True
        assert len(result) == 0

    def test_invalid_utf8(self):
        result = []
        # Invalid UTF-8 sequence
        success = append_segment(result, b"\xff\xfe", 100, 200)
        assert success is False
        assert len(result) == 0

    def test_multibyte_utf8(self):
        result = []
        success = append_segment(result, "Привет".encode("utf-8"), 50, 150)
        assert success is True
        assert len(result) == 1
        assert result[0].text == "Привет"


class TestGetValue:
    def test_get_value_from_dict(self):
        obj = {"key": "value", "number": 42}
        assert OpenAIWhisperAPIFileTranscriber.get_value(obj, "key") == "value"
        assert OpenAIWhisperAPIFileTranscriber.get_value(obj, "number") == 42

    def test_get_value_from_object(self):
        class TestObj:
            key = "value"
            number = 42

        obj = TestObj()
        assert OpenAIWhisperAPIFileTranscriber.get_value(obj, "key") == "value"
        assert OpenAIWhisperAPIFileTranscriber.get_value(obj, "number") == 42

    def test_get_value_missing_key_dict(self):
        obj = {"key": "value"}
        assert OpenAIWhisperAPIFileTranscriber.get_value(obj, "missing") is None
        assert OpenAIWhisperAPIFileTranscriber.get_value(obj, "missing", "default") == "default"

    def test_get_value_missing_attribute_object(self):
        class TestObj:
            key = "value"

        obj = TestObj()
        assert OpenAIWhisperAPIFileTranscriber.get_value(obj, "missing") is None
        assert OpenAIWhisperAPIFileTranscriber.get_value(obj, "missing", "default") == "default"


class TestOpenAIWhisperAPIFileTranscriber:
    @pytest.fixture
    def mock_openai_client(self):
        with patch(
            "buzz.transcriber.openai_whisper_api_file_transcriber.OpenAI"
        ) as mock:
            return_value = {
                "text": "",
                "segments": [{"start": 0, "end": 6.56, "text": "Hello"}],
            }
            mock.return_value.audio.transcriptions.create.return_value = Transcription(
                **return_value
            )
            mock.return_value.audio.translations.create.return_value = Translation(
                **return_value
            )
            yield mock

    def test_transcribe(self, mock_openai_client):
        file_path = os.path.join(
            os.path.dirname(os.path.realpath(__file__)),
            "../../testdata/whisper-french.mp3",
        )
        transcriber = OpenAIWhisperAPIFileTranscriber(
            task=FileTranscriptionTask(
                file_path=file_path,
                transcription_options=(
                    TranscriptionOptions(
                        openai_access_token=os.getenv("OPENAI_ACCESS_TOKEN"),
                    )
                ),
                file_transcription_options=(
                    FileTranscriptionOptions(file_paths=[file_path])
                ),
                model_path="",
            )
        )
        mock_completed = Mock()
        transcriber.completed.connect(mock_completed)
        transcriber.run()

        mock_openai_client.return_value.audio.transcriptions.create.assert_called()

        called_segments = mock_completed.call_args[0][0]

        assert len(called_segments) == 1
        assert called_segments[0].start == 0
        assert called_segments[0].end == 6560
        assert called_segments[0].text == "Hello"


class TestOpenAIWhisperAPIMetadata:
    def test_keeps_full_api_responses(self, metadata_dir):
        file_path = os.path.join(
            os.path.dirname(os.path.realpath(__file__)),
            "../../testdata/whisper-french.mp3",
        )
        task = FileTranscriptionTask(
            file_path=file_path,
            transcription_options=TranscriptionOptions(openai_access_token="key"),
            file_transcription_options=FileTranscriptionOptions(file_paths=[file_path]),
            model_path="",
        )
        response = Transcription(
            text="Hello",
            language="french",
            segments=[{
                "start": 0, "end": 6.56, "text": "Hello",
                "avg_logprob": -0.21, "no_speech_prob": 0.03,
            }],
        )

        with patch(
            "buzz.transcriber.openai_whisper_api_file_transcriber.OpenAI"
        ) as mock_openai:
            mock_openai.return_value.audio.transcriptions.create.return_value = response
            transcriber = OpenAIWhisperAPIFileTranscriber(task=task)
            segments = transcriber.transcribe()

        assert [segment.text for segment in segments] == ["Hello"]
        metadata = metadata_cache.load_metadata(task.uid, metadata_cache.OPENAI_API)
        assert metadata["model"] == transcriber.whisper_api_model
        assert len(metadata["responses"]) == 1
        assert metadata["responses"][0]["offset_ms"] == 0
        saved = metadata["responses"][0]["response"]
        assert saved["language"] == "french"
        assert saved["segments"][0]["no_speech_prob"] == 0.03
        assert saved["segments"][0]["avg_logprob"] == -0.21


class TestOpenAIWhisperAPIWordLevelTimings:
    @staticmethod
    def get_segments(tmp_path, response, model="whisper-1", offset_ms=0):
        file_path = str(tmp_path / "chunk.mp3")
        open(file_path, "wb").close()
        task = FileTranscriptionTask(
            file_path=file_path,
            transcription_options=TranscriptionOptions(
                openai_access_token="key", word_level_timings=True
            ),
            file_transcription_options=FileTranscriptionOptions(file_paths=[file_path]),
            model_path="",
        )

        with patch(
            "buzz.transcriber.openai_whisper_api_file_transcriber.OpenAI"
        ) as mock_openai:
            mock_openai.return_value.audio.transcriptions.create.return_value = response
            transcriber = OpenAIWhisperAPIFileTranscriber(task=task)
            transcriber.whisper_api_model = model
            return transcriber.get_segments_for_file(file_path, offset_ms=offset_ms)

    def test_keeps_text_when_response_has_no_words(self, tmp_path):
        # gpt-4o models are asked for json, which has text only
        response = Transcription(text="Bonjour le monde")

        segments = self.get_segments(
            tmp_path, response, model="gpt-4o-mini-transcribe", offset_ms=60000
        )

        assert [(s.start, s.end, s.text) for s in segments] == [
            (60000, 60000, "Bonjour le monde"),
        ]

    def test_openai_segments_without_words_are_not_read_as_whisper_cpp(self, tmp_path):
        # OpenAI segments have tokens, avg_logprob and no_speech_prob too,
        # but no words inside them
        response = TranscriptionVerbose.construct(
            task="transcribe",
            language="english",
            duration=3.0,
            text=" Hello world",
            segments=[{
                "id": 0, "seek": 0, "text": " Hello world", "start": 0.5, "end": 2.58,
                "tokens": [2425, 1002], "temperature": 0.0, "avg_logprob": -0.3,
                "compression_ratio": 1.0, "no_speech_prob": 0.01,
            }],
        )

        segments = self.get_segments(tmp_path, response)

        assert [(s.start, s.end, s.text) for s in segments] == [
            (500, 2580, " Hello world"),
        ]

    @pytest.mark.parametrize("nested", [{}, {"words": []}])
    def test_top_level_words_with_segment_timestamps(self, tmp_path, nested):
        # Some compatible servers return both segments and a flat list of words.
        response = TranscriptionVerbose.construct(
            language="english",
            duration=2.0,
            text="Hello world",
            segments=[{
                **nested,
                "id": 0, "seek": 0, "text": "Hello world", "start": 0.1, "end": 1.45,
                "tokens": [2464, 820], "temperature": 0.0, "avg_logprob": -0.2,
                "compression_ratio": 1.06, "no_speech_prob": 0.01,
            }],
            words=[
                {"word": "Hello", "start": 0.11, "end": 0.42},
                {"word": " world", "start": 0.65, "end": 1.375},
            ],
        )

        segments = self.get_segments(tmp_path, response, offset_ms=5000)

        assert segments == [
            Segment(start=5110, end=5420, text="Hello"),
            Segment(start=5650, end=6375, text=" world"),
        ]

    def test_whisper_cpp_words_are_merged_into_whole_words(self, tmp_path):
        # whisper.cpp server puts word timings inside each segment, in tokens
        response = TranscriptionVerbose.construct(
            task="transcribe",
            language="english",
            duration=3.0,
            text=" Hello world",
            segments=[{
                "id": 0, "text": " Hello world", "start": 0.0, "end": 2.58,
                "tokens": [2425, 1002, 1003], "avg_logprob": -0.3,
                "compression_ratio": None, "no_speech_prob": 0.01,
                "seek": None, "temperature": 0.0,
                "words": [
                    {"word": " Hello", "start": 0.2, "end": 1.38, "probability": 0.9},
                    {"word": " wor", "start": 1.38, "end": 2.0, "probability": 0.9},
                    {"word": "ld", "start": 2.0, "end": 2.58, "probability": 0.9},
                ],
            }],
        )

        segments = self.get_segments(tmp_path, response)

        assert [s.text for s in segments] == [" Hello", " world"]

    def test_whisper_cpp_last_word_of_segment_is_not_repeated(self, tmp_path):
        # The last word of a segment is appended when the segment ends, the
        # first word of the next segment must not append it again
        response = TranscriptionVerbose.construct(
            task="transcribe",
            language="english",
            duration=5.0,
            text=" Hello world How are you",
            segments=[
                {
                    "id": 0, "text": " Hello world", "start": 0.0, "end": 2.58,
                    "tokens": [2425, 1002], "avg_logprob": -0.3,
                    "compression_ratio": None, "no_speech_prob": 0.01,
                    "seek": None, "temperature": 0.0,
                    "words": [
                        {"word": " Hello", "start": 0.2, "end": 1.38, "probability": 0.9},
                        {"word": " world", "start": 1.38, "end": 2.58, "probability": 0.9},
                    ],
                },
                {
                    "id": 1, "text": " How are you", "start": 2.58, "end": 4.6,
                    "tokens": [1012, 366, 291], "avg_logprob": -0.3,
                    "compression_ratio": None, "no_speech_prob": 0.01,
                    "seek": None, "temperature": 0.0,
                    "words": [
                        {"word": " How", "start": 2.8, "end": 3.2, "probability": 0.9},
                        {"word": " are", "start": 3.2, "end": 3.6, "probability": 0.9},
                        {"word": " you", "start": 3.6, "end": 4.6, "probability": 0.9},
                    ],
                },
            ],
        )

        segments = self.get_segments(tmp_path, response)

        assert [(s.start, s.end, s.text) for s in segments] == [
            (200, 1380, " Hello"),
            (1380, 2580, " world"),
            (2800, 3200, " How"),
            (3200, 3600, " are"),
            (3600, 4600, " you"),
        ]

    def test_whisper_cpp_words_without_leading_space_keep_start_time(self, tmp_path):
        # Tokens in non-space languages (e.g. Chinese/Japanese) and some
        # segment-initial tokens do not start with a space. Each buffered word
        # must record the start time of its first token, not 0 or the previous
        # segment's last word.
        response = TranscriptionVerbose.construct(
            task="transcribe",
            language="chinese",
            duration=7.0,
            text="你好世界",
            segments=[
                {
                    "id": 0, "text": "你好", "start": 2.0, "end": 3.0,
                    "tokens": [101, 102], "avg_logprob": -0.3,
                    "compression_ratio": None, "no_speech_prob": 0.01,
                    "seek": None, "temperature": 0.0,
                    "words": [
                        {"word": "你", "start": 2.0, "end": 2.4, "probability": 0.9},
                        {"word": "好", "start": 2.4, "end": 3.0, "probability": 0.9},
                    ],
                },
                {
                    "id": 1, "text": "世界", "start": 5.0, "end": 6.0,
                    "tokens": [103, 104], "avg_logprob": -0.3,
                    "compression_ratio": None, "no_speech_prob": 0.01,
                    "seek": None, "temperature": 0.0,
                    "words": [
                        {"word": "世", "start": 5.0, "end": 5.5, "probability": 0.9},
                        {"word": "界", "start": 5.5, "end": 6.0, "probability": 0.9},
                    ],
                },
            ],
        )

        segments = self.get_segments(tmp_path, response, offset_ms=60000)

        assert [(s.start, s.end, s.text) for s in segments] == [
            (62000, 63000, "你好"),
            (65000, 66000, "世界"),
        ]

    def test_whisper_cpp_segment_starting_without_space_does_not_reuse_previous_start(
        self, tmp_path
    ):
        response = TranscriptionVerbose.construct(
            task="transcribe",
            language="english",
            duration=7.0,
            text=" Hello world How are, and bye",
            segments=[
                {
                    "id": 0, "text": " Hello, world", "start": 0.0, "end": 2.58,
                    "tokens": [2425, 1002], "avg_logprob": -0.3,
                    "compression_ratio": None, "no_speech_prob": 0.01,
                    "seek": None, "temperature": 0.0,
                    "words": [
                        {"word": " Hello", "start": 0.2, "end": 1.38, "probability": 0.9},
                        {"word": ", world", "start": 1.38, "end": 2.58, "probability": 0.9},
                    ],
                },
                {
                    "id": 1, "text": "How are", "start": 5.0, "end": 5.8,
                    "tokens": [1012, 366], "avg_logprob": -0.3,
                    "compression_ratio": None, "no_speech_prob": 0.01,
                    "seek": None, "temperature": 0.0,
                    "words": [
                        {"word": "Ho", "start": 5.0, "end": 5.2, "probability": 0.9},
                        {"word": "w", "start": 5.2, "end": 5.4, "probability": 0.9},
                        {"word": " are", "start": 5.4, "end": 5.8, "probability": 0.9},
                    ],
                },
                {
                    "id": 2, "text": ", and bye", "start": 6.0, "end": 6.8,
                    "tokens": [11, 293, 456], "avg_logprob": -0.3,
                    "compression_ratio": None, "no_speech_prob": 0.01,
                    "seek": None, "temperature": 0.0,
                    "words": [
                        {"word": ", and", "start": 6.0, "end": 6.4, "probability": 0.9},
                        {"word": " bye", "start": 6.4, "end": 6.8, "probability": 0.9},
                    ],
                },
            ],
        )

        segments = self.get_segments(tmp_path, response)

        assert [(s.start, s.end, s.text) for s in segments] == [
            (200, 1380, " Hello,"),
            (1380, 2580, " world"),
            (5000, 5400, "How"),
            (5400, 5800, " are"),
            (6000, 6400, ", and"),
            (6400, 6800, " bye"),
        ]

    @pytest.mark.parametrize("position", [0, 1])
    @pytest.mark.parametrize("text, kept", [("", []), (" Hm", [(3000, 4000, " Hm")])])
    def test_whisper_cpp_segment_without_words(self, tmp_path, position, text, kept):
        # whisper.cpp server leaves tokens and words out of a segment that has
        # only special tokens
        segments = [{
            "id": 0, "text": " Hello world", "start": 0.0, "end": 2.58,
            "tokens": [2425, 1002, 1003], "avg_logprob": -0.3,
            "no_speech_prob": 0.01, "temperature": 0.0,
            "words": [
                {"word": " Hello", "start": 0.2, "end": 1.38, "probability": 0.9},
                {"word": " wor", "start": 1.38, "end": 2.0, "probability": 0.9},
                {"word": "ld", "start": 2.0, "end": 2.58, "probability": 0.9},
            ],
        }]
        segments.insert(position, {
            "id": 1, "text": text, "start": 3.0, "end": 4.0,
            "avg_logprob": None, "no_speech_prob": 0.9, "temperature": 0.0,
        })
        response = TranscriptionVerbose.construct(
            task="transcribe", language="english", duration=4.0,
            text=" Hello world", segments=segments,
        )

        result = self.get_segments(tmp_path, response)

        words = [(200, 1380, " Hello"), (1380, 2580, " world")]
        assert [(s.start, s.end, s.text) for s in result] == (
            kept + words if position == 0 else words + kept
        )

    def test_translation_with_word_level_timings_keeps_segments(self, tmp_path):
        # The translations endpoint takes no timestamp_granularities, and its
        # response has segments without words
        file_path = str(tmp_path / "chunk.mp3")
        open(file_path, "wb").close()
        task = FileTranscriptionTask(
            file_path=file_path,
            transcription_options=TranscriptionOptions(
                openai_access_token="key",
                task=Task.TRANSLATE,
                word_level_timings=True,
            ),
            file_transcription_options=FileTranscriptionOptions(file_paths=[file_path]),
            model_path="",
        )
        response = TranslationVerbose.construct(
            language="english",
            duration=5.0,
            text=" Hello world How are you",
            segments=[
                {"id": 0, "text": " Hello world", "start": 0.0, "end": 2.58},
                {"id": 1, "text": " How are you", "start": 2.58, "end": 4.6},
            ],
        )

        transcriber = OpenAIWhisperAPIFileTranscriber(task=task)
        # autospec, so that an option the client does not accept raises
        with patch.object(
            type(transcriber.openai_client.audio.translations),
            "create",
            autospec=True,
            return_value=response,
        ):
            segments = transcriber.get_segments_for_file(file_path)

        assert [(s.start, s.end, s.text) for s in segments] == [
            (0, 2580, " Hello world"),
            (2580, 4600, " How are you"),
        ]


class TestOpenAIWhisperAPITimestamps:
    def test_rounds_segment_times_to_nearest_millisecond(self, tmp_path):
        file_path = str(tmp_path / "chunk.mp3")
        open(file_path, "wb").close()
        task = FileTranscriptionTask(
            file_path=file_path,
            transcription_options=TranscriptionOptions(openai_access_token="key"),
            file_transcription_options=FileTranscriptionOptions(file_paths=[file_path]),
            model_path="",
        )
        response = Transcription(
            text="Hello",
            segments=[{"start": 2.01, "end": 4.35, "text": "Hello"}],
        )

        with patch(
            "buzz.transcriber.openai_whisper_api_file_transcriber.OpenAI"
        ) as mock_openai:
            mock_openai.return_value.audio.transcriptions.create.return_value = response
            transcriber = OpenAIWhisperAPIFileTranscriber(task=task)
            segments = transcriber.get_segments_for_file(file_path)

        assert segments[0].start == 2010
        assert segments[0].end == 4350

    def test_whisper_cpp_server_word_times_are_seconds(self, tmp_path):
        file_path = str(tmp_path / "chunk.mp3")
        open(file_path, "wb").close()
        task = FileTranscriptionTask(
            file_path=file_path,
            transcription_options=TranscriptionOptions(
                openai_access_token="key", word_level_timings=True
            ),
            file_transcription_options=FileTranscriptionOptions(file_paths=[file_path]),
            model_path="",
        )
        # verbose_json of the whisper.cpp server, which gives times in seconds
        response = TranscriptionVerbose.construct(
            task="transcribe",
            language="english",
            duration=3.0,
            text=" Hello world",
            segments=[{
                "id": 0, "text": " Hello world", "start": 0.0, "end": 2.58,
                "tokens": [2425, 1002], "avg_logprob": -0.3,
                "compression_ratio": None, "no_speech_prob": 0.01,
                "seek": None, "temperature": 0.0,
                "words": [
                    {"word": " Hello", "start": 0.2, "end": 1.38, "probability": 0.9},
                    {"word": " world", "start": 1.38, "end": 2.58, "probability": 0.9},
                ],
            }],
        )

        with patch(
            "buzz.transcriber.openai_whisper_api_file_transcriber.OpenAI"
        ) as mock_openai:
            mock_openai.return_value.audio.transcriptions.create.return_value = response
            transcriber = OpenAIWhisperAPIFileTranscriber(task=task)
            segments = transcriber.get_segments_for_file(file_path, offset_ms=60000)

        assert [(s.start, s.end, s.text) for s in segments] == [
            (60200, 61380, " Hello"),
            (61380, 62580, " world"),
        ]


class TestOpenAIWhisperAPITemporaryFiles:
    @staticmethod
    def transcribe(tmp_path, created, converted_size, create_side_effect):
        file_path = str(tmp_path / "audio.wav")
        open(file_path, "wb").close()
        task = FileTranscriptionTask(
            file_path=file_path,
            transcription_options=TranscriptionOptions(openai_access_token="key"),
            file_transcription_options=FileTranscriptionOptions(file_paths=[file_path]),
            model_path="",
        )

        def fake_run(cmd, *args, **kwargs):
            if cmd[0] == "ffprobe":
                return subprocess.CompletedProcess(cmd, 0, stdout=b"60.0", stderr=b"")
            # ffmpeg writes the converted file or a chunk, the last argument
            created.append(cmd[-1])
            with open(cmd[-1], "wb") as f:
                f.truncate(converted_size if file_path in cmd else 1024)
            return subprocess.CompletedProcess(cmd, 0, stdout=b"", stderr=b"")

        with patch(
            "buzz.transcriber.openai_whisper_api_file_transcriber.subprocess.run",
            side_effect=fake_run,
        ), patch(
            "buzz.transcriber.openai_whisper_api_file_transcriber.OpenAI"
        ) as mock_openai:
            mock_openai.return_value.audio.transcriptions.create.side_effect = create_side_effect
            transcriber = OpenAIWhisperAPIFileTranscriber(task=task)
            return transcriber.transcribe()

    def test_removes_converted_mp3(self, tmp_path, metadata_dir):
        response = Transcription(
            text="Hello",
            segments=[{"start": 0, "end": 1.5, "text": "Hello"}],
        )
        created = []

        segments = self.transcribe(tmp_path, created, 1024, [response])

        assert [segment.text for segment in segments] == ["Hello"]
        assert len(created) == 1
        assert not os.path.exists(created[0])

    def test_removes_converted_mp3_and_chunk_when_request_fails(self, tmp_path):
        created = []

        # Over 25 MB, so the converted file is sent in two chunks
        with pytest.raises(Exception, match="request failed"):
            self.transcribe(
                tmp_path, created, 26 * 1024 * 1024, Exception("request failed")
            )

        assert len(created) == 2
        assert not any(os.path.exists(path) for path in created)

    def test_removes_partial_chunk_when_cutting_it_fails(self, tmp_path):
        created = []

        def fake_run(cmd, *args, **kwargs):
            if cmd[0] == "ffprobe":
                return subprocess.CompletedProcess(cmd, 0, stdout=b"60.0", stderr=b"")
            created.append(cmd[-1])
            with open(cmd[-1], "wb") as f:
                f.truncate(26 * 1024 * 1024)
            if "-to" in cmd:
                raise subprocess.CalledProcessError(1, cmd)
            return subprocess.CompletedProcess(cmd, 0, stdout=b"", stderr=b"")

        transcriber = self.create_transcriber(tmp_path)
        # Only models that return timestamps get the file in large chunks
        transcriber.whisper_api_model = "whisper-1"
        with patch(
            "buzz.transcriber.openai_whisper_api_file_transcriber.subprocess.run",
            side_effect=fake_run,
        ), pytest.raises(subprocess.CalledProcessError):
            transcriber.transcribe()

        assert len(created) == 2
        assert not any(os.path.exists(path) for path in created)

    def test_remove_temporary_files_after_terminated_thread(self, tmp_path):
        transcriber = self.create_transcriber(tmp_path)
        paths = [transcriber._temporary_mp3_path() for _ in range(2)]
        # The second file was never written
        open(paths[0], "wb").close()

        transcriber.remove_temporary_files()

        assert not any(os.path.exists(path) for path in paths)

    @staticmethod
    def create_transcriber(tmp_path):
        file_path = str(tmp_path / "audio.wav")
        open(file_path, "wb").close()
        task = FileTranscriptionTask(
            file_path=file_path,
            transcription_options=TranscriptionOptions(openai_access_token="key"),
            file_transcription_options=FileTranscriptionOptions(file_paths=[file_path]),
            model_path="",
        )
        return OpenAIWhisperAPIFileTranscriber(task=task)
