import json
import logging
import os
import pickle
import textwrap
import uuid
import wave

import numpy as np
import pytest

from buzz import metadata_cache
from buzz.model_loader import ModelDownloader, ModelType, TranscriptionModel
from buzz.plugins import engines, loader
from buzz.plugins.base import (
    BuzzPlugin,
    ConfigField,
    ConfigFieldType,
    EngineModel,
    LiveTranscriptionSession,
    PluginContext,
    PluginMetadata,
    TranscriptionEngine,
    TranscriptionRequest,
    import_plugin_module,
)
from buzz.plugins.loader import load_plugin_from_dir
from buzz.plugins.manager import PluginManager
from buzz.settings.settings import Settings
from buzz.transcriber.plugin_file_transcriber import PluginFileTranscriber
from buzz.transcriber.transcriber import (
    FileTranscriptionOptions,
    FileTranscriptionTask,
    Segment,
    Task,
    TranscriptionOptions,
)

ENGINE_KEY = "fake_plugin/fake"


class FakeSession(LiveTranscriptionSession):
    def __init__(self):
        self.chunks = []
        self.closed = False

    def transcribe(self, samples, initial_prompt=""):
        self.chunks.append((samples, initial_prompt))
        return f"chunk {len(self.chunks)}"

    def close(self):
        self.closed = True


class FakeEngine(TranscriptionEngine):
    id = "fake"
    name = "Fake Engine"
    description = "A fake engine"
    supports_live_transcription = True
    supports_translation = True

    def __init__(self):
        self.downloaded = False
        self.requests = []
        self.session = None
        self.fail_download = False
        self.cancel_during_transcription = None

    def models(self, context):
        return [EngineModel("small", "Small"), EngineModel("large", "Large")]

    def languages(self, model_id, context):
        if model_id == "large":
            return ["en", "lv", ("xx", "Example")]
        return ["en"]

    def options(self, model_id, context):
        return [
            ConfigField(
                key="beam", label="Beam", type=ConfigFieldType.INTEGER, default=5
            ),
            ConfigField(
                key="mode",
                label="Mode",
                type=ConfigFieldType.CHOICE,
                default="fast",
                choices=[("fast", "Fast"), ("slow", "Slow")],
            ),
        ]

    def model_path(self, model_id, context):
        return f"/models/{model_id}" if self.downloaded else None

    def download_model(self, model_id, context, progress, is_canceled):
        if self.fail_download:
            raise RuntimeError("no network")
        progress(5, 10)
        progress(10, 10)
        self.downloaded = True
        return f"/models/{model_id}"

    def transcribe_file(self, request, context):
        self.requests.append(request)
        request.progress(0.5)
        if self.cancel_during_transcription is not None:
            self.cancel_during_transcription()
        return [Segment(0, 1000, " hello "), Segment(1000, 2000, "world")]

    def start_live_session(self, request, context):
        self.requests.append(request)
        self.session = FakeSession()
        return self.session


class FakePlugin(BuzzPlugin):
    metadata = PluginMetadata(id="fake_plugin", name="Fake plugin")

    def __init__(self):
        self.engine = FakeEngine()

    def transcription_engines(self):
        return [self.engine]


def _context(_plugin):
    return PluginContext({}, None, None, logging.getLogger("test"))


@pytest.fixture()
def fake_engine():
    """Register FakeEngine as the only plugin engine, with no saved options."""
    Settings().settings.remove("plugins/engine_options")
    plugin = FakePlugin()
    engines.set_plugin_engines([plugin], _context)
    yield plugin.engine
    engines.clear()
    Settings().settings.remove("plugins/engine_options")


def _plugin_model(model_id="large"):
    return TranscriptionModel(
        model_type=ModelType.PLUGIN,
        plugin_engine_id=ENGINE_KEY,
        plugin_model_id=model_id,
    )


# --- base ---------------------------------------------------------------------


@pytest.mark.parametrize(
    "field,raw,expected",
    [
        (ConfigField("k", "K", ConfigFieldType.INTEGER, default=3), "7", 7),
        (ConfigField("k", "K", ConfigFieldType.INTEGER, default=3), "x", 3),
        (ConfigField("k", "K", ConfigFieldType.FLOAT, default=1.5), "2.25", 2.25),
        (ConfigField("k", "K", ConfigFieldType.BOOL, default=False), "true", True),
        (
            ConfigField("k", "K", ConfigFieldType.CHOICE, default="a", choices=[("a", "A"), ("b", "B")]),
            "b",
            "b",
        ),
        (
            ConfigField("k", "K", ConfigFieldType.CHOICE, default="a", choices=[("a", "A")]),
            "gone",
            "a",
        ),
        (ConfigField("k", "K", default="d"), None, "d"),
    ],
)
def test_config_field_coerce(field, raw, expected):
    assert field.coerce(raw) == expected


def test_base_engine_defaults():
    engine = TranscriptionEngine()
    context = _context(None)
    assert engine.models(context) == []
    assert engine.languages("", context) is None
    assert engine.options("", context) == []
    assert engine.model_path("", context) == ""
    assert BuzzPlugin().transcription_engines() == []
    with pytest.raises(NotImplementedError):
        engine.transcribe_file(None, context)


def test_import_plugin_module(tmp_path):
    plugin_dir = tmp_path / "helper_plugin"
    plugin_dir.mkdir()
    (plugin_dir / "plugin.py").write_text("")
    (plugin_dir / "helper.py").write_text("VALUE = 42\n")

    module = import_plugin_module(str(plugin_dir / "plugin.py"), "helper")
    assert module.VALUE == 42
    assert import_plugin_module(str(plugin_dir / "plugin.py"), "helper") is module


# --- registry -----------------------------------------------------------------


def test_registry_lists_engines_by_mode(fake_engine):
    assert [e.key for e in engines.list_engines()] == [ENGINE_KEY]
    assert [e.key for e in engines.list_engines(live=True)] == [ENGINE_KEY]

    fake_engine.supports_live_transcription = False
    assert engines.list_engines(live=True) == []


def test_registry_skips_broken_plugins():
    class Broken(BuzzPlugin):
        metadata = PluginMetadata(id="broken", name="Broken")

        def transcription_engines(self):
            raise RuntimeError("bug")

    class Invalid(BuzzPlugin):
        metadata = PluginMetadata(id="invalid", name="Invalid")

        def transcription_engines(self):
            return [object(), TranscriptionEngine()]  # no id

    engines.set_plugin_engines([Broken(), Invalid(), FakePlugin()], _context)
    try:
        assert [e.key for e in engines.list_engines()] == [ENGINE_KEY]
    finally:
        engines.clear()


def test_registered_engine_languages_get_labels(fake_engine):
    registered = engines.get_engine(ENGINE_KEY)
    languages = dict(registered.languages("large"))
    assert languages["xx"] == "Example"
    assert languages["en"]  # labelled by Buzz
    assert languages["en"] != "en"


def test_failing_engine_methods_are_treated_as_none(fake_engine):
    def fail(*args):
        raise RuntimeError("bug")

    fake_engine.models = fail
    fake_engine.languages = fail
    fake_engine.options = fail
    registered = engines.get_engine(ENGINE_KEY)
    assert registered.models() == []
    assert registered.languages("large") is None
    assert registered.options("large") == []


def test_resolve_options_precedence(fake_engine):
    registered = engines.get_engine(ENGINE_KEY)
    assert engines.resolve_options(registered, "large") == {"beam": 5, "mode": "fast"}

    engines.save_options(ENGINE_KEY, {"beam": 8, "__model_id__": "large"})
    assert engines.resolve_options(registered, "large") == {"beam": 8, "mode": "fast"}

    resolved = engines.resolve_options(
        registered, "large", {"mode": "slow", "unknown": 1}
    )
    assert resolved == {"beam": 8, "mode": "slow"}


def test_save_options_merges(fake_engine):
    engines.save_options(ENGINE_KEY, {"beam": 2})
    engines.save_options(ENGINE_KEY, {"mode": "slow"})
    assert engines.load_saved_options(ENGINE_KEY) == {"beam": 2, "mode": "slow"}

    engines.remove_saved_options("fake_plugin")
    assert engines.load_saved_options(ENGINE_KEY) == {}


def test_build_request(fake_engine):
    registered = engines.get_engine(ENGINE_KEY)
    options = TranscriptionOptions(
        model=_plugin_model(),
        language="lv",
        task=Task.TRANSLATE,
        initial_prompt="prompt",
        word_level_timings=True,
        plugin_options={"beam": "3"},
    )
    request = engines.build_request(registered, options, "/models/large")
    assert request.model_id == "large"
    assert request.model_path == "/models/large"
    assert request.language == "lv"
    assert request.task == "translate"
    # Not supported by FakeEngine, so not passed on
    assert request.initial_prompt == ""
    assert request.word_level_timings is False
    assert request.options == {"beam": 3, "mode": "fast"}

    fake_engine.supports_translation = False
    assert engines.build_request(registered, options, "").task == "transcribe"


# --- TranscriptionModel and downloads ----------------------------------------


def test_plugin_model_is_hidden_from_built_in_types():
    assert ModelType.PLUGIN.is_available() is False
    assert ModelType.PLUGIN not in [m for m in ModelType if m.is_available()]


def test_plugin_transcription_model(fake_engine):
    model = _plugin_model()
    assert model.is_available()
    assert str(model) == "Fake Engine (Large)"
    assert model.get_local_model_path() is None
    fake_engine.downloaded = True
    assert model.get_local_model_path() == "/models/large"


def test_plugin_transcription_model_without_engine():
    model = _plugin_model()
    assert not model.is_available()
    assert model.get_local_model_path() is None
    assert str(model) == f"{ENGINE_KEY} (large)"


def test_old_pickled_model_has_plugin_attributes():
    model = TranscriptionModel()
    del model.__dict__["plugin_engine_id"]
    del model.__dict__["plugin_model_id"]
    restored = pickle.loads(pickle.dumps(model))
    assert restored.plugin_engine_id is None
    assert restored.plugin_model_id is None
    assert restored.is_available()


def test_model_downloader_downloads_plugin_model(qtbot, fake_engine):
    downloader = ModelDownloader(model=_plugin_model())
    progress = []
    finished = []
    downloader.signals.progress.connect(progress.append)
    downloader.signals.finished.connect(finished.append)
    downloader.run()
    assert progress == [(5, 10), (10, 10)]
    assert finished == ["/models/large"]


def test_model_downloader_reports_plugin_errors(qtbot, fake_engine):
    fake_engine.fail_download = True
    downloader = ModelDownloader(model=_plugin_model())
    errors = []
    downloader.signals.error.connect(errors.append)
    downloader.run()
    assert errors == ["no network"]


def test_model_downloader_reports_missing_engine(qtbot):
    downloader = ModelDownloader(model=_plugin_model())
    errors = []
    downloader.signals.error.connect(errors.append)
    downloader.run()
    assert len(errors) == 1
    assert "fake_plugin" in errors[0]


# --- file transcription -------------------------------------------------------


def _task(tmp_path, **options):
    return FileTranscriptionTask(
        transcription_options=TranscriptionOptions(model=_plugin_model(), **options),
        file_transcription_options=FileTranscriptionOptions(),
        model_path="/models/large",
        file_path=str(tmp_path / "audio.wav"),
    )


def test_plugin_file_transcriber(qtbot, tmp_path, fake_engine):
    task = _task(tmp_path, language="lv", plugin_options={"mode": "slow"})
    transcriber = PluginFileTranscriber(task)
    progress = []
    completed = []
    transcriber.progress.connect(progress.append)
    transcriber.completed.connect(completed.append)
    transcriber.run()

    assert progress == [(50, 100)]
    assert [s.text for s in completed[0]] == ["hello", "world"]
    request = fake_engine.requests[0]
    assert request.file_path == task.file_path
    assert request.transcription_id == task.uid
    assert request.task_info is task
    assert request.language == "lv"
    assert request.options == {"beam": 5, "mode": "slow"}


def test_plugin_file_transcriber_cancel(qtbot, tmp_path, fake_engine):
    transcriber = PluginFileTranscriber(_task(tmp_path))
    fake_engine.cancel_during_transcription = transcriber.stop
    errors = []
    completed = []
    transcriber.error.connect(errors.append)
    transcriber.completed.connect(completed.append)
    transcriber.run()
    assert completed == []
    assert errors and "canceled" in errors[0].lower()
    assert fake_engine.requests[0].is_canceled()


def test_plugin_file_transcriber_without_engine(qtbot, tmp_path):
    transcriber = PluginFileTranscriber(_task(tmp_path))
    errors = []
    transcriber.error.connect(errors.append)
    transcriber.run()
    assert len(errors) == 1 and "fake_plugin" in errors[0]


def test_plugin_file_transcriber_rejects_bad_results(qtbot, tmp_path, fake_engine):
    fake_engine.transcribe_file = lambda request, context: ["not a segment"]
    transcriber = PluginFileTranscriber(_task(tmp_path))
    errors = []
    transcriber.error.connect(errors.append)
    transcriber.run()
    assert errors and "expected Segment" in errors[0]


def test_queue_worker_creates_plugin_transcriber(qtbot, tmp_path, fake_engine):
    from buzz.file_transcriber_queue_worker import (
        FileTranscriberQueueWorker,
        _CurrentTranscription,
    )

    worker = FileTranscriberQueueWorker()
    worker.current = _CurrentTranscription(task=_task(tmp_path))
    worker._create_transcriber()
    assert isinstance(worker.current.transcriber, PluginFileTranscriber)


# --- live recording -----------------------------------------------------------


def _recording_transcriber(sample_rate=16000):
    from buzz.transcriber.recording_transcriber import RecordingTranscriber

    return RecordingTranscriber(
        transcription_options=TranscriptionOptions(model=_plugin_model(), language="en"),
        input_device_index=None,
        sample_rate=sample_rate,
        model_path="/models/large",
        sounddevice=None,
    )


def test_recording_transcriber_plugin_session(qtbot, fake_engine):
    transcriber = _recording_transcriber()
    session = transcriber._load_model()
    assert session is fake_engine.session
    assert fake_engine.requests[0].language == "en"

    samples = np.ones(16000, dtype=np.float32)
    result = transcriber._transcribe(samples, session, "previous")
    assert result == {"text": "chunk 1"}
    # FakeEngine does not support initial prompts
    assert session.chunks[0][1] == ""

    finished = []
    transcriber.finished.connect(lambda: finished.append(True))
    transcriber._cleanup_model(session)
    assert session.closed
    assert finished == [True]


def test_recording_transcriber_resamples_for_plugins(qtbot, fake_engine):
    transcriber = _recording_transcriber(sample_rate=48000)
    session = transcriber._load_model()
    transcriber._transcribe(np.ones(48000, dtype=np.float32), session, "")
    samples = session.chunks[0][0]
    assert samples.dtype == np.float32
    assert samples.size == 16000


def test_recording_transcriber_reports_missing_engine(qtbot):
    transcriber = _recording_transcriber()
    errors = []
    transcriber.error.connect(errors.append)
    assert transcriber._load_model() is None
    assert len(errors) == 1


def test_recording_transcriber_reports_session_errors(qtbot, fake_engine):
    def fail(request, context):
        raise RuntimeError("model is broken")

    fake_engine.start_live_session = fail
    transcriber = _recording_transcriber()
    errors = []
    transcriber.error.connect(errors.append)
    assert transcriber._load_model() is None
    assert errors == ["model is broken"]


# --- plugin manager -------------------------------------------------------------

ENGINE_PLUGIN = textwrap.dedent(
    """
    from buzz.plugins.base import BuzzPlugin, PluginMetadata, TranscriptionEngine

    class Engine(TranscriptionEngine):
        id = "engine"
        name = "Engine"

    class EnginePlugin(BuzzPlugin):
        metadata = PluginMetadata(id="engine_plugin", name="Engine plugin")

        def __init__(self):
            self._engines = [Engine()]

        def transcription_engines(self):
            return self._engines
    """
)


@pytest.fixture()
def isolated_plugins_dir(tmp_path, monkeypatch):
    plugins_dir = tmp_path / "plugins"
    deps_dir = tmp_path / "deps"
    plugins_dir.mkdir()
    deps_dir.mkdir()
    monkeypatch.setattr(loader, "get_plugins_dir", lambda: str(plugins_dir))
    monkeypatch.setattr(loader, "get_plugins_deps_dir", lambda: str(deps_dir))
    monkeypatch.setattr(loader, "copy_bundled_plugins", lambda: None)
    yield plugins_dir
    engines.clear()


@pytest.fixture()
def manager_settings():
    settings = Settings(application="plugin-engines-test")
    settings.settings.setFallbacksEnabled(False)
    settings.settings.clear()
    yield settings
    settings.settings.clear()
    settings.settings.sync()


def test_manager_registers_engines_of_enabled_plugins(
    qtbot, isolated_plugins_dir, transcription_service, manager_settings
):
    plugin_dir = isolated_plugins_dir / "engine_plugin"
    plugin_dir.mkdir()
    (plugin_dir / "plugin.py").write_text(ENGINE_PLUGIN)

    manager = PluginManager(transcription_service, manager_settings)
    manager.initialize()
    # Plugins start disabled
    assert engines.get_engine("engine_plugin/engine") is None

    manager.set_enabled("engine_plugin", True)
    registered = engines.get_engine("engine_plugin/engine")
    assert registered is not None
    assert registered.context().log.name == "buzz.plugin.engine_plugin"

    engines.save_options("engine_plugin/engine", {"x": 1})
    manager.set_enabled("engine_plugin", False)
    assert engines.get_engine("engine_plugin/engine") is None

    manager.set_enabled("engine_plugin", True)
    manager.remove("engine_plugin")
    assert engines.get_engine("engine_plugin/engine") is None
    assert engines.load_saved_options("engine_plugin/engine") == {}


def test_manager_coerces_new_config_field_types(
    qtbot, isolated_plugins_dir, transcription_service, manager_settings
):
    plugin_dir = isolated_plugins_dir / "typed"
    plugin_dir.mkdir()
    (plugin_dir / "plugin.py").write_text(
        textwrap.dedent(
            """
            from buzz.plugins.base import (
                BuzzPlugin, PluginMetadata, ConfigField, ConfigFieldType,
            )

            class Typed(BuzzPlugin):
                metadata = PluginMetadata(id="typed", name="Typed", config_fields=[
                    ConfigField("n", "N", ConfigFieldType.INTEGER, default=1),
                    ConfigField("f", "F", ConfigFieldType.FLOAT, default=0.5),
                    ConfigField("c", "C", ConfigFieldType.CHOICE, default="a",
                                choices=[("a", "A"), ("b", "B")]),
                ])
            """
        )
    )
    manager = PluginManager(transcription_service, manager_settings)
    manager.initialize()
    assert manager.get_config("typed") == {"n": 1, "f": 0.5, "c": "a"}
    manager.set_config("typed", {"n": 4, "f": 1.25, "c": "b"})
    manager_settings.settings.sync()
    assert manager.get_config("typed") == {"n": 4, "f": 1.25, "c": "b"}


# --- database -------------------------------------------------------------------


def test_dao_stores_plugin_engine(transcription_dao, tmp_path, fake_engine):
    task = _task(tmp_path, plugin_options={"beam": 7})
    transcription_dao.create_transcription(task)
    transcription = transcription_dao.find_by_id(str(task.uid))
    assert transcription.model_type == "Plugin"
    assert transcription.plugin_engine_id == ENGINE_KEY
    assert transcription.plugin_model_id == "large"
    # Stored with every option resolved, so a restart uses the same values
    assert json.loads(transcription.plugin_options) == {"beam": 7, "mode": "fast"}

    copy_id = transcription_dao.copy_transcription(task.uid)
    copy = transcription_dao.find_by_id(str(copy_id))
    assert copy.plugin_engine_id == ENGINE_KEY
    assert copy.plugin_model_id == "large"


def test_task_runs_with_options_saved_in_history(transcription_service, tmp_path, fake_engine):
    # Folder watch tasks carry no option values, and the remembered ones can
    # change while the file is still copying
    engines.save_options(ENGINE_KEY, {"beam": 8})
    task = _task(tmp_path)
    transcription_service.create_transcription(task)
    engines.save_options(ENGINE_KEY, {"beam": 3})

    registered = engines.get_engine(ENGINE_KEY)
    request = engines.build_request(registered, task.transcription_options, "")
    saved = json.loads(transcription_service.get_transcription(task.uid).plugin_options)
    assert request.options == saved == {"beam": 8, "mode": "fast"}


def test_dao_leaves_plugin_columns_empty_for_built_in_models(transcription_dao, tmp_path):
    task = FileTranscriptionTask(
        transcription_options=TranscriptionOptions(),
        file_transcription_options=FileTranscriptionOptions(),
        model_path="",
        file_path=str(tmp_path / "audio.wav"),
    )
    transcription_dao.create_transcription(task)
    transcription = transcription_dao.find_by_id(str(task.uid))
    # Qt reads NULL text columns as ""
    assert not transcription.plugin_engine_id
    assert not transcription.plugin_options


# --- the bundled GigaAM plugin ----------------------------------------------------

GIGAAM_DIR = os.path.join("buzz", "plugins", "gigaam")


@pytest.fixture()
def gigaam():
    plugin = load_plugin_from_dir(GIGAAM_DIR)
    engines.set_plugin_engines(
        [plugin],
        lambda p: PluginContext({"cpu_threads": 2}, None, None, logging.getLogger()),
    )
    yield engines.get_engine("gigaam/gigaam")
    engines.clear()


def test_gigaam_is_bundled():
    assert "gigaam" in loader.BUNDLED_PLUGIN_IDS


def test_gigaam_engine(gigaam):
    engine = gigaam.engine
    assert gigaam.name == "GigaAM"
    assert engine.supports_file_transcription
    assert engine.supports_live_transcription
    models = gigaam.models()
    assert [m.id for m in models] == ["multilingual-v2-int8"]
    codes = [code for code, _label in gigaam.languages(models[0].id)]
    assert len(codes) == 21
    assert {"ba", "tt", "kk", "ky"} <= set(codes)
    assert engines.resolve_options(gigaam, models[0].id) == {"max_segment_seconds": 30}


def test_gigaam_model_path_needs_download(gigaam, tmp_path, monkeypatch):
    monkeypatch.setattr("buzz.model_loader.model_root_dir", str(tmp_path))
    assert gigaam.engine.model_path("multilingual-v2-int8", gigaam.context()) is None


def test_gigaam_verified_snapshot(gigaam, tmp_path, monkeypatch):
    model = import_plugin_module(os.path.join(GIGAAM_DIR, "plugin.py"), "model")
    # Pretend the pinned files are tiny ones we write ourselves.
    files = {}
    snapshot = model.snapshot_dir(str(tmp_path))
    snapshot.mkdir(parents=True)
    import hashlib

    for name in ("config.json", "NOTICE"):
        data = name.encode()
        (snapshot / name).write_bytes(data)
        files[name] = (hashlib.sha256(data).hexdigest(), len(data))
    monkeypatch.setattr(model, "FILES", files)

    def no_network(*args, **kwargs):
        raise AssertionError("verified files must not be downloaded again")

    monkeypatch.setattr(model, "_download_file", no_network)
    progress = []
    path = model.download_snapshot(str(tmp_path), lambda d, t: progress.append((d, t)), lambda: False)
    assert path == str(snapshot)
    assert progress[-1] == (sum(size for _d, size in files.values()),) * 2
    assert model.cached_snapshot(str(tmp_path)) == str(snapshot)

    # A changed file invalidates the snapshot
    (snapshot / "NOTICE").write_bytes(b"changed")
    assert model.cached_snapshot(str(tmp_path)) is None


def test_gigaam_download_cancel(gigaam, tmp_path, monkeypatch):
    model = import_plugin_module(os.path.join(GIGAAM_DIR, "plugin.py"), "model")

    def canceled(session, name, path, digest, on_bytes, is_canceled):
        raise model.DownloadCanceled()

    monkeypatch.setattr(model, "_download_file", canceled)
    assert model.download_snapshot(str(tmp_path), lambda d, t: None, lambda: True) is None


def test_gigaam_locales_match_source_strings():
    import ast

    with open(os.path.join(GIGAAM_DIR, "plugin.py"), encoding="utf-8") as f:
        tree = ast.parse(f.read())
    strings = {
        node.args[0].value
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and getattr(node.func, "id", None) == "_"
        and node.args
        and isinstance(node.args[0], ast.Constant)
    }
    locale_dir = os.path.join(GIGAAM_DIR, "locale")
    ai_summary_locales = sorted(os.listdir(os.path.join("buzz", "plugins", "ai_summary", "locale")))
    assert sorted(os.listdir(locale_dir)) == ai_summary_locales
    for name in ai_summary_locales:
        with open(os.path.join(locale_dir, name), encoding="utf-8") as f:
            translations = json.load(f)
        assert set(translations) == strings, name
        assert all(translations.values()), name


# --- review follow-ups ------------------------------------------------------------


def test_queue_worker_does_not_wait_for_canceled_plugin_engine(qtbot, tmp_path, fake_engine):
    import threading

    from PyQt6.QtCore import QThread
    from buzz.file_transcriber_queue_worker import FileTranscriberQueueWorker

    release = threading.Event()
    fake_engine.transcribe_file = lambda request, context: (
        release.wait(10) and [Segment(0, 1, "late")]
    )

    worker = FileTranscriberQueueWorker()
    completed = []
    worker.task_completed.connect(lambda task, segments: completed.append(task))
    worker.trigger_run.disconnect()  # run the queue by hand

    task = _task(tmp_path)
    worker.add_task(task)
    worker.run()
    assert isinstance(worker.current.transcriber, PluginFileTranscriber)
    thread = worker.current.transcriber_thread
    qtbot.waitUntil(thread.isRunning)

    worker.cancel_task(task.uid)  # returns at once, without terminating
    assert thread.isRunning()
    assert worker.is_running is False
    assert thread in worker._detached_threads

    release.set()
    qtbot.waitUntil(lambda: not worker._detached_threads, timeout=5000)
    qtbot.wait(50)
    # The canceled engine's late result is dropped
    assert completed == []


class _EldOptions:
    def __init__(self, language, model):
        self.language = language
        self.model = model


class _EldTask:
    file_path = "/tmp/a.wav"
    uid = "tid-1"

    def __init__(self, language, model):
        self.transcription_options = _EldOptions(language, model)


@pytest.mark.parametrize(
    "language,detected,expected",
    [
        (None, "lv", "lv"),  # supported by the "large" model: applied
        (None, "ja", None),  # not supported: left to the engine
        ("en", "lv", "en"),  # an explicit choice of a plugin engine is kept
    ],
)
def test_language_detection_respects_engine_languages(
    monkeypatch, fake_engine, language, detected, expected
):
    from buzz.plugins.enhanced_language_detection import plugin as eld
    from buzz.transcriber import whisper_cpp

    plugin = eld.EnhancedLanguageDetectionPlugin()
    monkeypatch.setattr(plugin, "_resolve_model_path", lambda c: "/fake/model.bin")
    monkeypatch.setattr(
        whisper_cpp.WhisperCpp, "detect_language", staticmethod(lambda f, m: detected)
    )

    class Service:
        def update_transcription_language(self, tid, lang):
            pass

    context = PluginContext({}, Service(), None, logging.getLogger("test"))
    task = _EldTask(language, _plugin_model("large"))
    plugin.before_transcription(task, context)
    assert task.transcription_options.language == expected


def test_get_config_from_worker_thread(
    qtbot, isolated_plugins_dir, transcription_service, manager_settings
):
    import threading

    plugin_dir = isolated_plugins_dir / "cfg"
    plugin_dir.mkdir()
    (plugin_dir / "plugin.py").write_text(
        textwrap.dedent(
            """
            from buzz.plugins.base import (
                BuzzPlugin, PluginMetadata, ConfigField, ConfigFieldType,
            )

            class Cfg(BuzzPlugin):
                metadata = PluginMetadata(id="cfg", name="Cfg", config_fields=[
                    ConfigField("n", "N", ConfigFieldType.INTEGER, default=1),
                ])
            """
        )
    )
    manager = PluginManager(transcription_service, manager_settings)
    manager.initialize()
    manager.set_config("cfg", {"n": 6})

    results = []
    thread = threading.Thread(target=lambda: results.append(manager.get_config("cfg")))
    thread.start()
    thread.join()
    assert results == [{"n": 6}]
    # The shared settings object is left at the top level
    assert manager_settings.settings.group() == ""


def test_output_file_name_uses_plugin_model(fake_engine):
    from buzz.transcriber.transcriber import OutputFormat, get_output_file_path

    path = get_output_file_path(
        file_path="/x/audio.mp3",
        task=Task.TRANSCRIBE,
        language="lv",
        model=_plugin_model("large"),
        output_format=OutputFormat.TXT,
        export_file_name_template="{{ input_file_name }} {{ model_type }} {{ model_size }}",
    )
    assert os.path.basename(path) == "audio Plugin large.txt"


def test_output_file_name_of_engine_without_models(
    qtbot, tmp_path, transcription_dao, fake_engine
):
    from buzz.transcriber.transcriber import OutputFormat

    settings = Settings()
    settings.set_value(
        Settings.Key.DEFAULT_EXPORT_FILE_NAME, "{{ input_file_name }} [{{ model_size }}]"
    )
    try:
        task = FileTranscriptionTask(
            transcription_options=TranscriptionOptions(model=_plugin_model("")),
            file_transcription_options=FileTranscriptionOptions(
                output_formats={OutputFormat.TXT}
            ),
            model_path="",
            file_path=str(tmp_path / "audio.wav"),
        )
        PluginFileTranscriber(task).run()
        assert os.listdir(tmp_path) == ["audio [].txt"]

        transcription_dao.create_transcription(task)
        transcription = transcription_dao.find_by_id(str(task.uid))
        path = transcription.get_output_file_path(OutputFormat.TXT)
        assert os.path.basename(path) == "audio [].txt"
    finally:
        settings.settings.remove(Settings.Key.DEFAULT_EXPORT_FILE_NAME.value)


def test_dao_does_not_store_whisper_size_for_plugins(transcription_dao, tmp_path, fake_engine):
    task = _task(tmp_path)
    transcription_dao.create_transcription(task)
    assert not transcription_dao.find_by_id(str(task.uid)).whisper_model_size


def test_preferences_keep_plugin_model_of_disabled_plugin():
    from PyQt6.QtCore import QSettings

    from buzz.widgets.preferences_dialog.models.file_transcription_preferences import (
        FileTranscriptionPreferences,
    )

    qsettings = Settings(application="plugin-engines-prefs-test").settings
    qsettings.clear()
    qsettings.setValue("model", _plugin_model())
    prefs = FileTranscriptionPreferences.load(qsettings)
    qsettings.clear()
    assert prefs.model.model_type == ModelType.PLUGIN
    assert prefs.model.plugin_engine_id == ENGINE_KEY


class _FakeResponse:
    def __init__(self, status_code, chunks):
        self.status_code = status_code
        self.chunks = chunks

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def close(self):
        pass

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")

    def iter_content(self, size):
        yield from self.chunks


class _FakeSession:
    def __init__(self, responses):
        self.responses = list(responses)
        self.requests = []

    def get(self, url, headers=None, **kwargs):
        self.requests.append(headers or {})
        return self.responses.pop(0)


def _gigaam_model_module():
    return import_plugin_module(os.path.join(GIGAAM_DIR, "plugin.py"), "model")


def test_gigaam_download_file_resumes_partial_file(tmp_path, monkeypatch):
    import hashlib

    model = _gigaam_model_module()
    monkeypatch.setattr(model.time, "sleep", lambda s: None)
    data = b"0123456789"
    digest = hashlib.sha256(data).hexdigest()
    path = tmp_path / "weights.onnx"
    (tmp_path / "weights.onnx.part").write_bytes(data[:4])

    session = _FakeSession([_FakeResponse(206, [data[4:7], data[7:]])])
    progress = []
    signature = model._download_file(
        session, "weights.onnx", path, digest, progress.append, lambda: False
    )
    assert session.requests == [{"Range": "bytes=4-"}]
    assert path.read_bytes() == data
    assert not (tmp_path / "weights.onnx.part").exists()
    assert progress == [4, 7, 10]  # bytes of the file, never counted twice
    assert signature.endswith(digest)


def test_gigaam_download_file_retries_after_errors(tmp_path, monkeypatch):
    import hashlib

    model = _gigaam_model_module()
    monkeypatch.setattr(model.time, "sleep", lambda s: None)
    data = b"payload"
    digest = hashlib.sha256(data).hexdigest()
    path = tmp_path / "f"

    session = _FakeSession(
        [
            _FakeResponse(500, []),
            _FakeResponse(200, [b"corrupt"]),  # checksum mismatch: retried
            _FakeResponse(200, [data]),
        ]
    )
    model._download_file(session, "f", path, digest, lambda n: None, lambda: False)
    assert path.read_bytes() == data

    failing = _FakeSession([_FakeResponse(200, [b"bad"])] * 3)
    with pytest.raises(ValueError, match="checksum"):
        model._download_file(failing, "f", tmp_path / "g", digest, lambda n: None, lambda: False)


def test_gigaam_download_file_cancel(tmp_path):
    model = _gigaam_model_module()
    session = _FakeSession([_FakeResponse(200, [b"a", b"b"])])
    with pytest.raises(model.DownloadCanceled):
        model._download_file(session, "f", tmp_path / "f", "x", lambda n: None, lambda: True)


def test_gigaam_cancel_while_waiting_for_response(tmp_path):
    model = _gigaam_model_module()
    part = tmp_path / "weights.part"
    part.write_bytes(b"partial")
    # The server ignores Range and returns the full file after Cancel.
    session = _FakeSession([_FakeResponse(200, [b"payload"])])
    progress = []
    with pytest.raises(model.DownloadCanceled):
        model._download_file(
            session,
            "weights",
            tmp_path / "weights",
            "x",
            progress.append,
            lambda: bool(session.requests),
        )
    assert progress == []
    assert part.read_bytes() == b"partial"


@pytest.mark.parametrize("already_canceled", [True, False])
def test_gigaam_cancel_before_or_during_load(gigaam, tmp_path, monkeypatch, already_canceled):
    canceled = already_canceled

    def load(request, context):
        nonlocal canceled
        assert not canceled
        canceled = True
        return FakeSession()

    monkeypatch.setattr(gigaam.engine, "_load", load)
    # A canceled task must not try to open the audio, even if it is gone.
    request = TranscriptionRequest(
        model_id="multilingual-v2-int8",
        model_path="",
        language=None,
        file_path=str(tmp_path / "missing.wav"),
        is_canceled=lambda: canceled,
    )
    assert gigaam.engine.transcribe_file(request, gigaam.context()) == []


def test_gigaam_transcribe_file(gigaam, tmp_path, monkeypatch, metadata_dir):
    path = tmp_path / "audio.wav"
    samples = np.full(16000 * 10 + 8000, 4096, dtype="<i2")
    with wave.open(str(path), "wb") as audio:
        audio.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
        audio.writeframes(samples.tobytes())

    session = FakeSession()
    monkeypatch.setattr(gigaam.engine, "_load", lambda request, context: session)
    request = TranscriptionRequest(
        model_id="multilingual-v2-int8",
        model_path="",
        language=None,
        file_path=str(path),
        transcription_id=uuid.uuid4(),
        options={"max_segment_seconds": 10},
    )
    segments = gigaam.engine.transcribe_file(request, gigaam.context())
    assert [s.text for s in segments] == ["chunk 1", "chunk 2"]
    assert [len(chunk) for chunk, _ in session.chunks] == [160000, 8000]
    metadata = metadata_cache.load_metadata(request.transcription_id, "gigaam")
    assert metadata["chunks"][-1]["chunk_end"] == 10.5


def test_gigaam_falls_back_to_detection_for_unsupported_language(gigaam, monkeypatch):
    runtime = import_plugin_module(os.path.join(GIGAAM_DIR, "plugin.py"), "runtime")
    created = []
    monkeypatch.setattr(
        runtime,
        "MultilingualRNNT",
        lambda path, language, threads: created.append((language, threads)),
    )
    monkeypatch.setattr(os.path, "isdir", lambda path: True)
    for language, expected in [("ja", None), ("kz", "kk"), ("tt", "tt"), (None, None)]:
        request = engines.build_request(
            gigaam,
            TranscriptionOptions(
                model=TranscriptionModel(
                    model_type=ModelType.PLUGIN, plugin_engine_id="gigaam/gigaam"
                ),
                language=language,
            ),
            "/models/gigaam",
        )
        gigaam.engine._load(request, gigaam.context())
        assert created[-1] == (expected, 2)
