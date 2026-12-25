from email import policy
from email.parser import BytesParser
from unittest.mock import Mock

import httpx
import numpy as np
import pytest
from openai import OpenAI

from buzz.model_loader import ModelType, TranscriptionModel
from buzz.settings.settings import Settings
from buzz.transcriber import recording_transcriber
from buzz.transcriber.transcriber import Task, TranscriptionOptions


@pytest.mark.parametrize(
    "base_url,env_url,model,task,language,expected_host,expected_model,language_field",
    [
        (None, None, None, Task.TRANSCRIBE, "fr", "api.openai.com",
         "gpt-transcribe", "languages[]"),
        (None, None, None, Task.TRANSCRIBE, None, "api.openai.com",
         "gpt-transcribe", None),
        ("https://api.openai.com/v1/", None, "gpt-transcribe", Task.TRANSCRIBE,
         "fr", "api.openai.com", "gpt-transcribe", "languages[]"),
        (None, None, "whisper-1", Task.TRANSCRIBE, "fr", "api.openai.com",
         "whisper-1", "language"),
        (None, None, None, Task.TRANSLATE, "fr", "api.openai.com",
         "whisper-1", None),
        ("https://example.test/v1", None, None, Task.TRANSCRIBE, "fr",
         "example.test", "whisper-1", "language"),
        ("https://example.test/v1", None, "gpt-transcribe", Task.TRANSCRIBE, "fr",
         "example.test", "gpt-transcribe", "language"),
        (None, "https://example.test/v1", None, Task.TRANSCRIBE, "fr",
         "example.test", "whisper-1", "language"),
    ],
)
def test_live_recording_openai_payload(
    monkeypatch, base_url, env_url, model, task, language,
    expected_host, expected_model, language_field,
):
    if env_url:
        monkeypatch.setenv("OPENAI_BASE_URL", env_url)
    else:
        monkeypatch.delenv("OPENAI_BASE_URL", raising=False)

    values = {}
    if base_url is not None:
        values[Settings.Key.CUSTOM_OPENAI_BASE_URL] = base_url
    if model is not None:
        values[Settings.Key.OPENAI_API_MODEL] = model

    class TestSettings:
        Key = Settings.Key

        def value(self, key, default_value):
            return values.get(key, default_value)

    monkeypatch.setattr(recording_transcriber, "Settings", TestSettings)
    requests = []

    def handle_request(request):
        requests.append(request)
        return httpx.Response(200, json={"text": "bonjour"})

    with httpx.Client(transport=httpx.MockTransport(handle_request)) as transport:
        monkeypatch.setattr(
            "openai.OpenAI", lambda **kwargs: OpenAI(http_client=transport, **kwargs)
        )
        transcriber = recording_transcriber.RecordingTranscriber(
            transcription_options=TranscriptionOptions(
                language=language,
                initial_prompt="Test prompt",
                task=task,
                model=TranscriptionModel(model_type=ModelType.OPEN_AI_WHISPER_API),
                openai_access_token="test-key",
            ),
            input_device_index=None,
            sample_rate=16000,
            model_path="",
            sounddevice=Mock(),
        )
        transcriber.is_running = True
        transcriber._load_model()
        result = transcriber._transcribe_via_api(np.zeros(1600, dtype=np.float32), None)

    assert result == {"text": "bonjour"}
    (request,) = requests
    assert request.method == "POST"
    assert request.url.host == expected_host
    if task == Task.TRANSCRIBE:
        assert request.url.path == "/v1/audio/transcriptions"
    else:
        assert request.url.path == "/v1/audio/translations"
    multipart = BytesParser(policy=policy.default).parsebytes(
        f"Content-Type: {request.headers['content-type']}\r\n\r\n".encode()
        + request.content
    )
    fields = {}
    for part in multipart.iter_parts():
        name = part.get_param("name", header="content-disposition")
        if name == "file":
            assert part.get_payload(decode=True).startswith(b"RIFF")
        else:
            fields[name] = part.get_content()
    assert fields.pop("model") == expected_model
    assert fields.pop("prompt") == "Test prompt"
    if expected_host == "api.openai.com" and expected_model == "gpt-transcribe":
        assert "response_format" not in fields
    else:
        assert fields.pop("response_format") == "json"
    assert fields == ({language_field: language} if language_field else {})
