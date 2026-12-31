"""Requests Buzz sends to OpenAI and to OpenAI-compatible servers, checked at the
HTTP level through the real client."""

import io
import json
import re
import threading
from email import policy
from email.parser import BytesParser
from unittest.mock import Mock

import httpx
import numpy as np
import openai
import pytest
import soundfile

from buzz import metadata_cache, openai_api
from buzz.model_loader import ModelType, TranscriptionModel
from buzz.settings.settings import Settings
from buzz.transcriber import openai_transcription
from buzz.transcriber.openai_whisper_api_file_transcriber import (
    OpenAIWhisperAPIFileTranscriber,
)
from buzz.transcriber.recording_transcriber import RecordingTranscriber
from buzz.transcriber.transcriber import (
    FileTranscriptionOptions,
    FileTranscriptionTask,
    Task,
    TranscriptionOptions,
)

SAMPLE_RATE = 16000
CUSTOM_URL = "https://example.test/v1"
VERBOSE = {
    "text": " Hello",
    "segments": [{"id": 0, "start": 0.5, "end": 2.0, "text": " Hello"}],
}


def tone(seconds):
    t = np.arange(int(seconds * SAMPLE_RATE)) / SAMPLE_RATE
    return (0.3 * np.sin(2 * np.pi * 220 * t)).astype(np.float32)


def silence(seconds):
    return np.zeros(int(seconds * SAMPLE_RATE), dtype=np.float32)


class Server:
    """Records the requests and answers them with ``respond(path, fields)``."""

    def __init__(self, respond):
        self.respond = respond
        self.requests = []
        self.lock = threading.Lock()

    def __call__(self, request):
        path = request.url.path
        content_type = request.headers["content-type"]
        if content_type.startswith("application/json"):
            fields = json.loads(request.content)
        else:
            message = BytesParser(policy=policy.default).parsebytes(
                f"Content-Type: {content_type}\r\n\r\n".encode() + request.content
            )
            fields = {}
            for part in message.iter_parts():
                name = part.get_param("name", header="content-disposition")
                body = part.get_payload(decode=True)
                fields[name] = body if name == "file" else body.decode()
        with self.lock:
            self.requests.append((request.url.host, path, fields))
        status, body = self.respond(path, fields)
        return httpx.Response(status, json=body)


def gpt_transcribe(path, fields):
    if path.endswith("/chat/completions"):
        text = fields["messages"][-1]["content"]
        message = {"role": "assistant", "content": f"English {text}"}
        return 200, {
            "id": "1", "object": "chat.completion", "created": 0, "model": "m",
            "choices": [{"index": 0, "finish_reason": "stop", "message": message}],
        }
    return 200, {"text": "Bonjour", "languages": [{"code": "fr"}]}


@pytest.fixture
def serve(monkeypatch):
    """Point the OpenAI client at a fake server, with the given preferences."""
    monkeypatch.delenv("OPENAI_BASE_URL", raising=False)
    monkeypatch.setattr(openai_transcription, "_rejected_languages", set())
    monkeypatch.setattr(openai_api, "_missing_models", set())
    settings = Settings()
    keys = (Settings.Key.CUSTOM_OPENAI_BASE_URL, Settings.Key.OPENAI_API_MODEL)
    previous = [settings.value(key, "") for key in keys]
    real_client = openai.OpenAI

    def start(respond, base_url="", model=""):
        for key, value in zip(keys, (base_url, model)):
            settings.set_value(key, value)
        server = Server(respond)

        def client(**kwargs):
            transport = httpx.Client(transport=httpx.MockTransport(server))
            return real_client(http_client=transport, **kwargs)

        monkeypatch.setattr("openai.OpenAI", client)
        monkeypatch.setattr(
            "buzz.transcriber.openai_whisper_api_file_transcriber.OpenAI", client
        )
        return server

    yield start
    for key, value in zip(keys, previous):
        settings.set_value(key, value)


def file_transcriber(tmp_path, samples, **options):
    path = str(tmp_path / "audio.wav")
    soundfile.write(path, samples, SAMPLE_RATE)
    return OpenAIWhisperAPIFileTranscriber(
        FileTranscriptionTask(
            file_path=path,
            transcription_options=TranscriptionOptions(
                openai_access_token="key", **options
            ),
            file_transcription_options=FileTranscriptionOptions(file_paths=[path]),
            model_path="",
        )
    )


def transcribe_recording(**options):
    transcriber = RecordingTranscriber(
        transcription_options=TranscriptionOptions(
            openai_access_token="key",
            model=TranscriptionModel(model_type=ModelType.OPEN_AI_WHISPER_API),
            **options,
        ),
        input_device_index=None,
        sample_rate=SAMPLE_RATE,
        model_path="",
        sounddevice=Mock(),
    )
    transcriber.is_running = True
    transcriber._load_model()
    return transcriber._transcribe_via_api(tone(0.1), None)["text"]


@pytest.mark.parametrize(
    "model,base_url,expected",
    [
        ("", None, "gpt-transcribe"),
        (None, "https://api.openai.com/v1/", "gpt-transcribe"),
        ("whisper-1", "https://api.openai.com/v1", "gpt-transcribe"),
        (" whisper-1 ", "https://eu.api.openai.com/v1", "gpt-transcribe"),
        ("gpt-live-transcribe", "", "gpt-transcribe"),
        ("gpt-4o-transcribe", "", "gpt-4o-transcribe"),
        ("", CUSTOM_URL, "whisper-1"),
        ("whisper-1", CUSTOM_URL, "whisper-1"),
        ("whisper-large-v3", CUSTOM_URL, "whisper-large-v3"),
        ("", "http://127.0.0.1:3003", "whisper-1"),
        ("", "https://api.openai.com.example.test/v1", "whisper-1"),
        ("", "https://example.test/api.openai.com/v1", "whisper-1"),
    ],
)
def test_resolve_model(model, base_url, expected):
    assert openai_transcription.resolve_model(model, base_url) == expected


@pytest.mark.parametrize(
    "model,expected",
    [
        ("gpt-transcribe", True),
        ("openai/gpt-transcribe", True),
        ("gpt-4o-mini-transcribe-2025-12-15", True),
        ("whisper-1", False),
        ("whisper-large-v3", False),
    ],
)
def test_is_text_only_model(model, expected):
    assert openai_transcription.is_text_only_model(model) is expected


class TestSplitAtPauses:
    @staticmethod
    def split(*parts):
        samples = np.concatenate(parts)
        spans = openai_transcription.split_at_pauses(samples, SAMPLE_RATE)
        # Nothing is left out or sent twice
        assert spans[0][0] == 0
        assert spans[-1][1] == len(samples)
        assert all(a[1] == b[0] for a, b in zip(spans, spans[1:]))
        assert all(s <= a < b <= e for s, e, a, b in spans)
        return [tuple(position / SAMPLE_RATE for position in span) for span in spans]

    def test_cuts_in_pause_and_times_speech(self):
        spans = self.split(silence(1), tone(4), silence(1), tone(4), silence(1))

        assert len(spans) == 2
        assert spans[0][2:] == pytest.approx((1, 5), abs=0.05)
        assert spans[1][2:] == pytest.approx((6, 10), abs=0.05)

    @pytest.mark.parametrize("seconds", [30, 60.01])
    def test_limits_length_without_pauses(self, seconds):
        spans = self.split(tone(seconds))

        limit = openai_transcription.MAX_SPAN_SECONDS + 0.1
        assert all(end - start <= limit for start, end, _, _ in spans)

    def test_only_silence(self):
        assert self.split(silence(30))

    def test_shorter_than_a_frame(self):
        assert len(self.split(tone(0.005))) == 1

    def test_no_audio(self):
        assert openai_transcription.split_at_pauses(silence(0), SAMPLE_RATE) == []


class TestFileTranscription:
    SPEECH = (tone(4), silence(1), tone(4))

    def test_openai_segments_have_times(self, serve, tmp_path, metadata_dir):
        server = serve(gpt_transcribe, model="whisper-1")
        transcriber = file_transcriber(
            tmp_path, np.concatenate(self.SPEECH), language="fr", initial_prompt="Hi"
        )

        segments = transcriber.transcribe()

        assert [s.text for s in segments] == ["Bonjour", "Bonjour"]
        assert [s.start for s in segments] == pytest.approx([0, 5000], abs=50)
        assert [s.end for s in segments] == pytest.approx([4000, 9000], abs=50)
        for host, path, fields in server.requests:
            assert (host, path) == ("api.openai.com", "/v1/audio/transcriptions")
            audio, rate = soundfile.read(io.BytesIO(fields.pop("file")))
            assert rate == SAMPLE_RATE
            assert len(audio) / rate == pytest.approx(4.5, abs=0.2)
            assert fields == {
                "model": "gpt-transcribe", "response_format": "json",
                "language": "fr", "prompt": "Hi",
            }
        saved = metadata_cache.load_metadata(
            transcriber.transcription_task.uid, metadata_cache.OPENAI_API
        )
        assert saved["model"] == "gpt-transcribe"
        assert len(saved["responses"]) == 2
        assert saved["responses"][1]["response"]["languages"] == [{"code": "fr"}]

    def test_segments_keep_order_of_audio(self, serve, tmp_path):
        def respond(path, fields):
            return 200, {"text": str(len(fields["file"]))}

        serve(respond)
        transcriber = file_transcriber(tmp_path, tone(90))

        starts = [s.start for s in transcriber.transcribe()]

        assert len(starts) > 4
        assert starts == sorted(starts)

    def test_openai_translation(self, serve, tmp_path):
        server = serve(gpt_transcribe)
        transcriber = file_transcriber(tmp_path, tone(2), task=Task.TRANSLATE)

        assert [s.text for s in transcriber.transcribe()] == ["English Bonjour"]
        assert [path for _, path, _ in server.requests] == [
            "/v1/audio/transcriptions", "/v1/chat/completions",
        ]

    def test_parts_without_speech_give_no_segments(self, serve, tmp_path):
        server = serve(lambda path, fields: (200, {"text": ""}))
        transcriber = file_transcriber(tmp_path, silence(2), task=Task.TRANSLATE)

        assert transcriber.transcribe() == []
        # No text, so nothing to translate
        assert len(server.requests) == 1

    def test_failed_request_fails_the_transcription(self, serve, tmp_path):
        serve(lambda path, fields: (401, {"error": {"message": "bad key"}}))

        with pytest.raises(openai.AuthenticationError):
            file_transcriber(tmp_path, tone(60)).transcribe()

    def test_stop_sends_no_more_requests(self, serve, tmp_path):
        def respond(path, fields):
            transcriber.stop()
            return gpt_transcribe(path, fields)

        server = serve(respond)
        transcriber = file_transcriber(tmp_path, tone(300))

        with pytest.raises(Exception, match="canceled"):
            transcriber.transcribe()
        assert len(server.requests) < 20

    @pytest.mark.parametrize(
        "task,endpoint",
        [(Task.TRANSCRIBE, "transcriptions"), (Task.TRANSLATE, "translations")],
    )
    @pytest.mark.parametrize("from_environment", [False, True])
    def test_compatible_server_keeps_whisper_1_format(
        self, serve, tmp_path, monkeypatch, task, endpoint, from_environment
    ):
        server = serve(
            lambda path, fields: (200, VERBOSE),
            base_url="" if from_environment else CUSTOM_URL,
        )
        if from_environment:
            monkeypatch.setenv("OPENAI_BASE_URL", CUSTOM_URL)

        segments = file_transcriber(tmp_path, tone(2), task=task).transcribe()

        assert [(s.start, s.end, s.text) for s in segments] == [(500, 2000, " Hello")]
        ((host, path, fields),) = server.requests
        assert (host, path) == ("example.test", f"/v1/audio/{endpoint}")
        assert fields["model"] == "whisper-1"
        assert fields["response_format"] == "verbose_json"


class TestRejectedLanguage:
    @staticmethod
    def respond(path, fields):
        if "language" in fields:
            return 400, {"error": {
                "message": "Language code 'haw' is not recognized.",
                "param": "language", "code": "invalid_value",
            }}
        return gpt_transcribe(path, fields)

    def test_is_named_in_prompt(self, serve):
        server = serve(self.respond)

        for _ in range(2):
            text = transcribe_recording(language="haw", initial_prompt="Aloha")
            assert text == "Bonjour"

        # The failed request is not repeated the second time
        assert ["language" in f for _, _, f in server.requests] == [True, False, False]
        retried = server.requests[1][2]
        assert re.search(r"\(haw\)\. Aloha$", retried["prompt"])
        # The file is sent again in full
        assert retried["file"] == server.requests[0][2]["file"]


class TestTranslationModel:
    @staticmethod
    def respond_without(*missing, status=404, code="model_not_found"):
        def respond(path, fields):
            if fields["model"] in missing:
                return status, {"error": {"message": "No model", "code": code}}
            return gpt_transcribe(path, fields)

        return respond

    @staticmethod
    def translation_models(server):
        return [f["model"] for _, path, f in server.requests if "chat" in path]

    def test_retired_model_is_replaced(self, serve):
        server = serve(self.respond_without("gpt-6-luna"))

        for _ in range(2):
            assert transcribe_recording(task=Task.TRANSLATE) == "English Bonjour"

        # The retired model is not tried the second time
        assert self.translation_models(server) == [
            "gpt-6-luna", "chat-latest", "chat-latest",
        ]

    def test_other_errors_do_not_change_the_model(self, serve):
        server = serve(
            self.respond_without("gpt-6-luna", status=401, code="invalid_api_key")
        )

        assert transcribe_recording(task=Task.TRANSLATE).startswith("Error:")
        assert self.translation_models(server) == ["gpt-6-luna"]

    def test_no_model_left_is_an_error(self, serve):
        serve(self.respond_without("gpt-6-luna", "chat-latest"))

        for _ in range(2):
            assert transcribe_recording(task=Task.TRANSLATE).startswith("Error:")


class TestRecording:
    def test_openai(self, serve):
        server = serve(gpt_transcribe, model="whisper-1")

        assert transcribe_recording(language="fr") == "Bonjour"
        ((_, path, fields),) = server.requests
        assert path == "/v1/audio/transcriptions"
        assert fields["model"] == "gpt-transcribe"
        assert fields["language"] == "fr"

    def test_openai_translation(self, serve):
        server = serve(gpt_transcribe)

        assert transcribe_recording(task=Task.TRANSLATE) == "English Bonjour"
        assert [path for _, path, _ in server.requests] == [
            "/v1/audio/transcriptions", "/v1/chat/completions",
        ]

    @pytest.mark.parametrize(
        "task,endpoint",
        [(Task.TRANSCRIBE, "transcriptions"), (Task.TRANSLATE, "translations")],
    )
    def test_compatible_server(self, serve, task, endpoint):
        server = serve(lambda path, fields: (200, {"text": "Hi"}), base_url=CUSTOM_URL)

        assert transcribe_recording(task=task) == "Hi"
        ((host, path, fields),) = server.requests
        assert (host, path) == ("example.test", f"/v1/audio/{endpoint}")
        assert fields["model"] == "whisper-1"
