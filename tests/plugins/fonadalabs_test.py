"""Tests for the FonadaLabs plugin without contacting the cloud API."""

import ast
import io
import json
import uuid
import wave
from pathlib import Path

import numpy as np
import pytest

from buzz.plugins.base import PluginContext, TranscriptionRequest, import_plugin_module
from buzz.plugins import loader
from buzz.plugins.loader import load_plugin_from_dir


PLUGIN_DIR = "buzz/plugins/fonadalabs"


@pytest.fixture
def plugin():
    return load_plugin_from_dir(PLUGIN_DIR)


@pytest.fixture
def runtime():
    return import_plugin_module(f"{PLUGIN_DIR}/plugin.py", "runtime")


def test_engine_and_secret_setting(plugin):
    assert "fonadalabs" in loader.BUNDLED_PLUGIN_IDS
    engine = plugin.transcription_engines()[0]
    assert engine.name == "FonadaLabs Kapture 3.1"
    assert engine.supports_file_transcription and engine.supports_live_transcription
    assert engine.models(None)[0].id == "kapture_v3_1"
    assert set(engine.languages("kapture_v3_1", None)) == {
        "bn",
        "en",
        "gu",
        "hi",
        "kn",
        "ml",
        "mr",
        "or",
        "pa",
        "ta",
        "te",
    }
    assert plugin.metadata.config_fields[0].type.value == "password"


def test_mode_and_fallback_validation(runtime):
    assert runtime.validate_options("hi", {"mode": "codemix"})[0] == "codemix"
    with pytest.raises(ValueError, match="Code-mix"):
        runtime.validate_options("bn", {"mode": "codemix"})
    with pytest.raises(ValueError, match="requires automatic"):
        runtime.validate_options("hi", {"fallback_language": "ta"})
    with pytest.raises(ValueError, match="at most 500"):
        runtime.validate_options("auto", {"hotwords": ",".join(["a"] * 501)})


def test_wav_and_request_fields(runtime, monkeypatch):
    seen = {}

    class Response:
        ok = True
        status_code = 200

        def json(self):
            return {"text": "नमस्ते", "transcript_chunks": []}

    def post(url, **kwargs):
        seen.update(url=url, **kwargs)
        return Response()

    monkeypatch.setattr(runtime.requests, "post", post)
    result = runtime.transcribe_samples(
        np.zeros(16_000, dtype=np.float32),
        "test-key",
        "auto",
        {},
    )
    assert result["text"] == "नमस्ते"
    assert seen["data"] == {"language_id": "auto"}
    with wave.open(io.BytesIO(seen["files"]["file"][1])) as wav:
        assert wav.getframerate() == 16_000
        assert wav.getnchannels() == 1
        assert wav.getnframes() == 16_000


def test_file_segments_use_server_timestamps(runtime):
    response = {
        "text": "hello",
        "transcript_chunks": [{"text": "hello", "start_s": 0.2, "end_s": 0.8}],
    }
    assert runtime.response_segments(response, 0, 16_000) == [(200, 800, "hello")]
    assert runtime.response_segments(response, 1000, 16_000) == [(1200, 1800, "hello")]
    assert runtime.response_segments({"text": "hi"}, 2000, 16_000) == [
        (2000, 3000, "hi")
    ]


def test_decode_splits_audio_without_losing_samples(runtime, monkeypatch, tmp_path):
    monkeypatch.setattr(runtime, "MAX_SAMPLES", 16_000)
    path = tmp_path / "long.wav"
    with wave.open(str(path), "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(16_000)
        wav.writeframes(np.zeros(40_000, dtype="<i2").tobytes())
    chunks = list(runtime._decoded_chunks(str(path)))
    assert [chunk.size for chunk in chunks] == [16_000, 16_000, 8_000]


def test_file_over_25_mib_stays_within_upload_limit(runtime, monkeypatch, tmp_path):
    path = tmp_path / "large.wav"
    frames = 16 * 60 * runtime.SAMPLE_RATE + 160_000
    with wave.open(str(path), "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(runtime.SAMPLE_RATE)
        block = b"\0" * (runtime.SAMPLE_RATE * 2)
        for _ in range(frames // runtime.SAMPLE_RATE):
            wav.writeframesraw(block)
        wav.writeframesraw(b"\0" * ((frames % runtime.SAMPLE_RATE) * 2))
    assert path.stat().st_size > 25 * 1024 * 1024

    upload_sizes = []

    class Response:
        ok = True
        status_code = 200

        def json(self):
            return {"text": "", "transcript_chunks": []}

    def post(url, **kwargs):
        upload_sizes.append(len(kwargs["files"]["file"][1]))
        return Response()

    monkeypatch.setattr(runtime.requests, "post", post)
    sample_counts = []
    for chunk in runtime._decoded_chunks(str(path)):
        sample_counts.append(chunk.size)
        runtime.transcribe_samples(chunk, "test-key", "hi", {})

    assert sum(sample_counts) == frames
    assert len(sample_counts) == 17
    assert all(count <= runtime.MAX_SAMPLES for count in sample_counts)
    assert all(size <= runtime.MAX_UPLOAD_BYTES for size in upload_sizes)


def test_api_error_omits_key(runtime, monkeypatch):
    class Response:
        ok = False
        status_code = 400
        reason = "Bad Request"

        def json(self):
            return {
                "detail": {
                    "error": "invalid_language",
                    "message": "Unsupported language",
                }
            }

    monkeypatch.setattr(runtime.requests, "post", lambda *args, **kwargs: Response())
    with pytest.raises(RuntimeError, match="Unsupported language") as error:
        runtime.transcribe_samples(
            np.zeros(16_000, dtype=np.float32), "private-key", "hi", {}
        )
    assert "private-key" not in str(error.value)


def test_upstream_error_retries_then_succeeds(runtime, monkeypatch):
    statuses = iter([502, 502, 200])
    waits = []

    class Response:
        def __init__(self, status_code):
            self.status_code = status_code
            self.ok = status_code == 200

        def json(self):
            return {"text": "done"} if self.ok else {"detail": {"message": "upstream failed"}}

    monkeypatch.setattr(runtime.requests, "post", lambda *args, **kwargs: Response(next(statuses)))
    monkeypatch.setattr(runtime.time, "sleep", waits.append)
    result = runtime.transcribe_samples(np.zeros(16_000, dtype=np.float32), "key", "hi", {})
    assert result["text"] == "done"
    assert waits == [2, 4]


def test_missing_key_is_rejected_before_live_session(plugin):
    context = PluginContext(
        config={}, transcription_service=None, settings=None, logger=None
    )
    request = TranscriptionRequest(
        model_id="kapture_v3_1", model_path="", language="hi"
    )
    with pytest.raises(ValueError, match="API key"):
        plugin.transcription_engines()[0].start_live_session(request, context)


def test_v3_default_language_is_concrete(plugin, monkeypatch):
    engine = plugin.transcription_engines()[0]
    request = TranscriptionRequest(model_id="kapture_v3_1", model_path="", language=None)
    context = PluginContext(config={"api_key": "key"}, transcription_service=None, settings=None, logger=None)
    key, language, _ = engine._settings(request, context)
    assert key == "key"
    assert language == "en"


def test_bundled_locales_contain_plugin_strings():
    root = Path(PLUGIN_DIR)
    tree = ast.parse((root / "plugin.py").read_text(encoding="utf-8"))
    strings = {
        node.args[0].value
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "_"
        and node.args
        and isinstance(node.args[0], ast.Constant)
        and isinstance(node.args[0].value, str)
    }
    locales = "ca_ES da_DK de_DE es_ES fr it_IT ja_JP ko_KR lv_LV nl pl_PL pt_BR ru tr_TR uk_UA zh_CN zh_TW".split()
    for locale in locales:
        values = json.loads(
            (root / "locale" / f"{locale}.json").read_text(encoding="utf-8")
        )
        assert strings <= values.keys()
        assert all(values[key] for key in strings)


def test_file_engine_uses_buzz_segments_and_saves_metadata(
    plugin, runtime, monkeypatch, tmp_path, metadata_dir
):
    from buzz import metadata_cache

    monkeypatch.setattr(runtime, "MAX_SAMPLES", 16_000)
    path = tmp_path / "sample.wav"
    with wave.open(str(path), "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(16_000)
        wav.writeframes(np.zeros(40_000, dtype="<i2").tobytes())

    responses = iter(
        [
            {
                "text": "one",
                "transcript_chunks": [{"text": "one", "start_s": 0, "end_s": 1}],
            },
            {
                "text": "two",
                "transcript_chunks": [{"text": "two", "start_s": 0, "end_s": 1}],
            },
            {
                "text": "last",
                "transcript_chunks": [{"text": "last", "start_s": 0, "end_s": 0.5}],
            },
        ]
    )
    monkeypatch.setattr(runtime, "transcribe_samples", lambda *args: next(responses))
    request = TranscriptionRequest(
        model_id="kapture_v3_1",
        model_path="",
        language="hi",
        file_path=str(path),
        transcription_id=uuid.uuid4(),
    )
    context = PluginContext(
        config={"api_key": "private-key"},
        transcription_service=None,
        settings=None,
        logger=None,
    )
    segments = plugin.transcription_engines()[0].transcribe_file(request, context)
    assert [(segment.start, segment.end, segment.text) for segment in segments] == [
        (0, 1000, "one"),
        (1000, 2000, "two"),
        (2000, 2500, "last"),
    ]
    saved = metadata_cache.load_metadata(
        request.transcription_id, metadata_cache.FONADALABS
    )
    assert [entry["offset_ms"] for entry in saved["responses"]] == [0, 1000, 2000]
    assert "private-key" not in str(saved)


def test_file_progress_tracks_processed_audio(runtime, monkeypatch, tmp_path):
    monkeypatch.setattr(runtime, "MAX_SAMPLES", 16_000)
    path = tmp_path / "three_seconds.wav"
    with wave.open(str(path), "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(16_000)
        wav.writeframes(np.zeros(40_000, dtype="<i2").tobytes())

    monkeypatch.setattr(
        runtime, "transcribe_samples", lambda *args: {"text": "", "transcript_chunks": []}
    )
    progress = []
    request = TranscriptionRequest(
        model_id="kapture_v3_1", model_path="", language="hi", file_path=str(path),
        progress=progress.append,
    )
    runtime.transcribe_file(request, "test-key", "hi", {})
    assert progress[0] == 0
    assert progress[1:4] == pytest.approx([0.4, 0.8, 0.99])
    assert progress[-1] == 1


def test_rate_limit_resumes_same_audio(runtime, monkeypatch):
    uploads = []
    waits = []

    class Response:
        def __init__(self, status):
            self.status_code = status
            self.ok = status == 200

        def json(self):
            if self.ok:
                return {"text": "done"}
            return {"detail": {"error": "rate_limit_exceeded", "details": {"retry_after_seconds": 2}}}

    def post(*args, **kwargs):
        uploads.append(kwargs["files"]["file"][1])
        return Response(429 if len(uploads) == 1 else 200)

    monkeypatch.setattr(runtime.requests, "post", post)
    monkeypatch.setattr(runtime.time, "sleep", waits.append)
    assert runtime.transcribe_samples(np.zeros(16000), "key", "hi", {})["text"] == "done"
    assert uploads[0] == uploads[1]
    assert sum(waits) == 3
