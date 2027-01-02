import os
import textwrap
import uuid

import pytest

from buzz.plugins import loader
from buzz.plugins.loader import PluginLoadError, load_plugin_from_dir
from buzz.plugins.manager import PluginManager
from buzz.settings.settings import Settings
from buzz.transcriber.transcriber import Segment


VALID_PLUGIN = textwrap.dedent(
    """
    from buzz.plugins.base import (
        BuzzPlugin, PluginMetadata, ConfigField, ConfigFieldType,
    )

    class MyPlugin(BuzzPlugin):
        metadata = PluginMetadata(
            id="my_plugin",
            name="My Plugin",
            config_fields=[
                ConfigField(key="text", label="Text", default="hello"),
                ConfigField(key="flag", label="Flag",
                            type=ConfigFieldType.BOOL, default=True),
                ConfigField(key="secret", label="Secret",
                            type=ConfigFieldType.PASSWORD),
            ],
        )

        def before_transcription(self, task, context):
            return task.file_path + ".processed"

        def after_transcription(self, task, segments, context):
            return segments + [__import__("buzz.transcriber.transcriber",
                fromlist=["Segment"]).Segment(0, 1, "added")]

        def on_complete(self, transcription_id, task, segments, context):
            context.config["_ran"] = True
    """
)


def _write_plugin(plugin_dir, source=VALID_PLUGIN):
    os.makedirs(plugin_dir, exist_ok=True)
    with open(os.path.join(plugin_dir, "plugin.py"), "w") as f:
        f.write(source)
    return plugin_dir


@pytest.fixture()
def isolated_plugins(tmp_path, monkeypatch):
    """Point the loader at temp dirs and stub keyring + bundled-copy."""
    plugins_dir = tmp_path / "plugins"
    deps_dir = tmp_path / "deps"
    plugins_dir.mkdir()
    deps_dir.mkdir()

    monkeypatch.setattr(loader, "get_plugins_dir", lambda: str(plugins_dir))
    monkeypatch.setattr(loader, "get_plugins_deps_dir", lambda: str(deps_dir))
    monkeypatch.setattr(loader, "copy_bundled_plugins", lambda: None)

    secrets = {}
    import buzz.plugins.manager as manager_module

    monkeypatch.setattr(
        manager_module.keyring_store, "get_secret", lambda name: secrets.get(name, "")
    )
    monkeypatch.setattr(
        manager_module.keyring_store,
        "set_secret",
        lambda name, value: secrets.__setitem__(name, value),
    )
    monkeypatch.setattr(
        manager_module.keyring_store,
        "delete_secret",
        lambda name: secrets.pop(name, None),
    )
    return plugins_dir, deps_dir, secrets


@pytest.fixture()
def plugin_settings():
    """An isolated Settings instance so tests don't pollute real QSettings."""
    settings = Settings(application="plugins-test")
    # Don't fall back to the shared org-level settings file.
    settings.settings.setFallbacksEnabled(False)
    settings.settings.clear()
    settings.settings.sync()
    yield settings
    settings.settings.clear()
    settings.settings.sync()


def test_load_valid_plugin(tmp_path):
    plugin_dir = _write_plugin(str(tmp_path / "my_plugin"))
    plugin = load_plugin_from_dir(plugin_dir)
    assert plugin.metadata.id == "my_plugin"
    assert plugin.metadata.name == "My Plugin"


def test_load_invalid_plugin_no_subclass(tmp_path):
    plugin_dir = _write_plugin(str(tmp_path / "bad"), source="x = 1\n")
    with pytest.raises(PluginLoadError):
        load_plugin_from_dir(plugin_dir)


def test_manager_discovers_and_orders(qtbot, isolated_plugins, transcription_service, plugin_settings):
    plugins_dir, _deps, _secrets = isolated_plugins
    _write_plugin(str(plugins_dir / "my_plugin"))

    manager = PluginManager(transcription_service, plugin_settings)
    manager.initialize()

    assert "my_plugin" in manager.plugins
    assert "my_plugin" in manager.order


def test_config_persistence_and_password(qtbot, isolated_plugins, transcription_service, plugin_settings):
    plugins_dir, _deps, secrets = isolated_plugins
    _write_plugin(str(plugins_dir / "my_plugin"))

    manager = PluginManager(transcription_service, plugin_settings)
    manager.initialize()

    # Defaults come through.
    cfg = manager.get_config("my_plugin")
    assert cfg["text"] == "hello"
    assert cfg["flag"] is True

    manager.set_config(
        "my_plugin", {"text": "world", "flag": False, "secret": "s3cr3t"}
    )

    cfg = manager.get_config("my_plugin")
    assert cfg["text"] == "world"
    assert cfg["flag"] is False
    # Password stored via keyring, not QSettings.
    assert cfg["secret"] == "s3cr3t"
    assert secrets["plugin:my_plugin:secret"] == "s3cr3t"

    # Cleanup settings pollution.
    manager.remove("my_plugin")


def test_enable_and_order(qtbot, isolated_plugins, transcription_service, plugin_settings):
    plugins_dir, _deps, _secrets = isolated_plugins
    _write_plugin(str(plugins_dir / "a"))
    _write_plugin(
        str(plugins_dir / "b"),
        source=VALID_PLUGIN.replace('"my_plugin"', '"b_plugin"').replace(
            "MyPlugin", "BPlugin"
        ),
    )

    manager = PluginManager(transcription_service, plugin_settings)
    manager.initialize()

    assert manager.enabled_plugins_in_order() == []

    for pid in manager.order:
        manager.set_enabled(pid, True)
    assert len(manager.enabled_plugins_in_order()) == 2

    first = manager.order[0]
    manager.move(first, 1)
    assert manager.order[1] == first

    for pid in list(manager.plugins.keys()):
        manager.remove(pid)


DEPS_PLUGIN = (
    VALID_PLUGIN.replace('"my_plugin"', '"deps_plugin"')
    .replace("MyPlugin", "DepsPlugin")
    .replace('name="My Plugin",', 'name="Deps", pip_dependencies=["somepkg>=1"],')
)


@pytest.fixture()
def pip_calls(monkeypatch):
    """Record pip installs instead of running them; set .fail to make them raise."""
    from buzz import pip_utils

    class _Recorder(list):
        fail = False

    calls = _Recorder()

    def _fake_pip_install(packages, extra_args=None, progress_callback=None):
        calls.append(list(packages))
        if calls.fail:
            raise RuntimeError("pip install failed with exit code 1")

    monkeypatch.setattr(pip_utils, "pip_install", _fake_pip_install)
    return calls


def test_disabled_plugin_deps_not_installed_on_startup(
    qtbot, isolated_plugins, transcription_service, plugin_settings, pip_calls
):
    plugins_dir, _deps, _secrets = isolated_plugins
    _write_plugin(str(plugins_dir / "deps_plugin"), source=DEPS_PLUGIN)

    manager = PluginManager(transcription_service, plugin_settings)
    manager.initialize()

    assert "deps_plugin" in manager.plugins
    assert pip_calls == []
    assert manager.needs_dependency_install("deps_plugin") is True


def test_enabling_plugin_installs_deps_once(
    qtbot, isolated_plugins, transcription_service, plugin_settings, pip_calls
):
    plugins_dir, _deps, _secrets = isolated_plugins
    _write_plugin(str(plugins_dir / "deps_plugin"), source=DEPS_PLUGIN)

    manager = PluginManager(transcription_service, plugin_settings)
    manager.initialize()
    manager.set_enabled("deps_plugin", True)

    assert pip_calls == [["somepkg>=1"]]
    assert manager.is_enabled("deps_plugin")
    assert manager.needs_dependency_install("deps_plugin") is False

    # Next launch: already installed, so no pip run.
    restarted = PluginManager(transcription_service, plugin_settings)
    restarted.initialize()
    assert pip_calls == [["somepkg>=1"]]
    assert restarted.is_enabled("deps_plugin")


def test_enabling_plugin_with_failing_deps_keeps_it_disabled(
    qtbot, isolated_plugins, transcription_service, plugin_settings, pip_calls
):
    plugins_dir, _deps, _secrets = isolated_plugins
    _write_plugin(str(plugins_dir / "deps_plugin"), source=DEPS_PLUGIN)

    manager = PluginManager(transcription_service, plugin_settings)
    manager.initialize()
    pip_calls.fail = True

    with pytest.raises(RuntimeError):
        manager.set_enabled("deps_plugin", True)
    assert not manager.is_enabled("deps_plugin")


def test_enabled_plugin_with_failing_deps_is_disabled_on_startup(
    qtbot, isolated_plugins, transcription_service, plugin_settings, pip_calls
):
    plugins_dir, _deps, _secrets = isolated_plugins
    _write_plugin(str(plugins_dir / "deps_plugin"), source=DEPS_PLUGIN)

    # Enabled by an earlier version, but its deps are not installed for this one.
    plugin_settings.settings.setValue("plugins/enabled/deps_plugin", True)
    pip_calls.fail = True

    manager = PluginManager(transcription_service, plugin_settings)
    manager.initialize()
    assert pip_calls == [["somepkg>=1"]]
    assert not manager.is_enabled("deps_plugin")

    # Not retried on the next launch.
    restarted = PluginManager(transcription_service, plugin_settings)
    restarted.initialize()
    assert pip_calls == [["somepkg>=1"]]
    assert not restarted.is_enabled("deps_plugin")


def test_retired_bundled_plugin_is_removed(
    qtbot, isolated_plugins, transcription_service, plugin_settings, pip_calls
):
    plugins_dir, _deps, _secrets = isolated_plugins
    retired = DEPS_PLUGIN.replace('"deps_plugin"', '"deep_filter_net"')
    _write_plugin(str(plugins_dir / "deep_filter_net"), source=retired)
    _write_plugin(str(plugins_dir / "a"))

    qsettings = plugin_settings.settings
    qsettings.setValue("plugins/enabled/deep_filter_net", True)
    qsettings.setValue("plugins/order", ["deep_filter_net"])
    qsettings.setValue("plugins/config/deep_filter_net/keep_denoised_file", True)

    manager = PluginManager(transcription_service, plugin_settings)
    manager.initialize()

    assert not (plugins_dir / "deep_filter_net").exists()
    assert "deep_filter_net" not in manager.plugins
    assert "deep_filter_net" not in manager.order
    assert "deep_filter_net" not in manager.enabled
    assert pip_calls == []
    assert qsettings.value("plugins/config/deep_filter_net/keep_denoised_file") is None
    # Other cached plugins are untouched.
    assert "my_plugin" in manager.plugins


def test_ai_summary_on_complete_writes_notes(monkeypatch):
    from buzz.plugins.ai_summary import plugin as ai_summary
    from buzz.plugins.base import PluginContext

    captured = {}

    class _Message:
        content = "A short summary."

    class _Choice:
        message = _Message()

    class _Completion:
        choices = [_Choice()]

    class _FakeClient:
        def __init__(self, *args, **kwargs):
            self.chat = self

        @property
        def completions(self):
            return self

        def create(self, *args, **kwargs):
            return _Completion()

    _FakeClient.base_url = "https://example.com/v1/"
    monkeypatch.setattr(ai_summary, "OpenAI", _FakeClient, raising=False)
    # Patch the import inside _summarize.
    import openai

    monkeypatch.setattr(openai, "OpenAI", _FakeClient)

    class _Service:
        def update_transcription_notes(self, tid, notes):
            captured["notes"] = (tid, notes)

    class _Task:
        file_path = "/tmp/a.wav"
        original_file_path = "/tmp/a.wav"

    context = PluginContext(
        config={
            "api_key": "key",
            "api_url": "https://example.com/v1",
            "model": "gpt-4o-mini",
            "prompt": "Summarise",
            "save_to_notes": True,
            "save_to_file": False,
        },
        transcription_service=_Service(),
        settings=None,
        logger=__import__("logging").getLogger("test"),
    )

    plugin = ai_summary.AISummaryPlugin()
    plugin.on_complete("tid-1", _Task(), [Segment(0, 1, "hello world")], context)

    assert captured["notes"] == ("tid-1", "A short summary.")


def test_transcript_resizer_loads():
    from buzz.plugins.loader import load_plugin_from_dir

    plugin = load_plugin_from_dir("buzz/plugins/transcript_resizer")
    assert plugin.metadata.id == "transcript_resizer"
    keys = [f.key for f in plugin.metadata.config_fields]
    assert "merge_by_gap" in keys and "max_length" in keys


def test_transcript_resizer_skips_without_word_timings():
    from buzz.plugins.transcript_resizer import plugin as resizer
    from buzz.plugins.base import PluginContext
    import logging

    replaced = {}

    class _Service:
        def replace_transcription_segments(self, tid, segs):
            replaced["called"] = True

    class _Options:
        word_level_timings = False

    class _Task:
        transcription_options = _Options()
        file_path = "/tmp/a.wav"
        original_file_path = "/tmp/a.wav"

    ctx = PluginContext(
        config={}, transcription_service=_Service(), settings=None,
        logger=logging.getLogger("test"),
    )
    resizer.TranscriptResizerPlugin().on_complete("tid", _Task(), [], ctx)
    assert "called" not in replaced


def test_transcript_resizer_regroups_with_word_timings(tmp_path, monkeypatch):
    from buzz.plugins.transcript_resizer import plugin as resizer
    from buzz.plugins.base import PluginContext
    from buzz.transcriber.transcriber import Segment
    import logging

    # A real (silent) audio file so load_audio succeeds.
    audio = tmp_path / "a.wav"
    audio.write_bytes(b"")  # load_audio is mocked, content irrelevant

    captured = {}

    class _DBSeg:
        def __init__(self, text, start, end):
            self.text = text
            self.start_time = start
            self.end_time = end

    class _Service:
        def get_transcription_segments(self, transcription_id):
            return [_DBSeg("Hello.", 0, 100), _DBSeg("World.", 100, 200)]

        def replace_transcription_segments(self, tid, segs):
            captured["segs"] = segs

    class _Options:
        word_level_timings = True
        language = "en"

    class _Task:
        transcription_options = _Options()
        file_path = str(audio)
        original_file_path = str(audio)

    # Mock the heavy audio + stable_whisper machinery.
    import buzz.whisper_audio as wa
    monkeypatch.setattr(wa, "load_audio", lambda path: b"audio")

    class _ResSeg:
        def __init__(self, start, end, text):
            self.start = start
            self.end = end
            self.text = text

    class _Result:
        segments = [_ResSeg(0.0, 2.0, "Hello. World.")]

    import stable_whisper
    monkeypatch.setattr(
        stable_whisper, "transcribe_any",
        lambda func, **kw: (func(kw.get("audio")), _Result())[1],
    )

    ctx = PluginContext(
        config={"merge_by_gap": True, "merge_gap_seconds": "0.2",
                "split_by_max_length": True, "max_length": "42",
                "split_by_punctuation": True, "punctuation": ".?!"},
        transcription_service=_Service(), settings=None,
        logger=logging.getLogger("test"),
    )
    resizer.TranscriptResizerPlugin().on_complete(
        "tid", _Task(), [Segment(0, 100, "Hello.")], ctx
    )

    assert "segs" in captured
    assert len(captured["segs"]) == 1
    assert captured["segs"][0].text == "Hello. World."
    assert captured["segs"][0].start == 0
    assert captured["segs"][0].end == 2000  # 2.0s * 100


@pytest.mark.parametrize(
    "language,sentences",
    [
        ("ur", ["موسم اچھا ہے۔", "آپ کہاں ہیں؟", "گھر پر۔"]),
        ("ar", ["أين أنت؟", "أنا في البيت."]),
        ("hi", ["मौसम अच्छा है।", "मैं घर पर हूँ।"]),
    ],
)
@pytest.mark.parametrize(
    "config,pause", [({}, 0), ({"split_by_punctuation": False}, 1000)]
)
def test_transcript_resizer_ends_sentences_at_urdu_arabic_and_hindi_marks(
    tmp_path, monkeypatch, language, sentences, config, pause
):
    from buzz.plugins.transcript_resizer import plugin as resizer
    from buzz.plugins.base import PluginContext
    from types import SimpleNamespace
    import logging
    import numpy as np

    audio = tmp_path / "a.wav"
    audio.write_bytes(b"")

    words = []
    time = 0
    for sentence in sentences:
        for word in sentence.split():
            words.append(SimpleNamespace(text=word, start_time=time, end_time=time + 300))
            time += 300
        time += pause

    captured = {}
    service = SimpleNamespace(
        get_transcription_segments=lambda transcription_id: words,
        replace_transcription_segments=lambda tid, segs: captured.update(segs=segs),
    )
    task = SimpleNamespace(
        transcription_options=SimpleNamespace(word_level_timings=True, language=language),
        file_path=str(audio),
        original_file_path=str(audio),
    )

    import buzz.whisper_audio as wa
    monkeypatch.setattr(wa, "load_audio", lambda path: np.zeros(16000, dtype=np.float32))

    ctx = PluginContext(
        config=config, transcription_service=service, settings=None,
        logger=logging.getLogger("test"),
    )
    resizer.TranscriptResizerPlugin().on_complete("tid", task, [], ctx)

    assert [segment.text.strip() for segment in captured["segs"]] == sentences


def test_transcript_resizer_keeps_millisecond_timestamps(tmp_path, monkeypatch):
    from buzz.plugins.transcript_resizer import plugin as resizer
    from buzz.plugins.base import PluginContext
    import logging

    audio = tmp_path / "a.wav"
    audio.write_bytes(b"")

    captured = {}

    class _Service:
        def get_transcription_segments(self, transcription_id):
            return []

        def replace_transcription_segments(self, tid, segs):
            captured["segs"] = segs

    class _Options:
        word_level_timings = True
        language = "en"

    class _Task:
        transcription_options = _Options()
        file_path = str(audio)
        original_file_path = str(audio)

    import buzz.whisper_audio as wa
    monkeypatch.setattr(wa, "load_audio", lambda path: b"audio")

    class _ResSeg:
        def __init__(self, start, end, text):
            self.start = start
            self.end = end
            self.text = text

    class _Result:
        # 2010 ms and 4020 ms after the plugin's own / 1000
        segments = [_ResSeg(2.01, 4.02, "Hello.")]

    import stable_whisper
    monkeypatch.setattr(stable_whisper, "transcribe_any", lambda func, **kw: _Result())

    ctx = PluginContext(
        config={}, transcription_service=_Service(), settings=None,
        logger=logging.getLogger("test"),
    )
    resizer.TranscriptResizerPlugin().on_complete("tid", _Task(), [], ctx)

    assert captured["segs"][0].start == 2010
    assert captured["segs"][0].end == 4020


def test_transcript_resizer_joins_cantonese_words_without_spaces(tmp_path, monkeypatch):
    import logging
    import sys
    import types

    from buzz.plugins.transcript_resizer import plugin as resizer
    from buzz.plugins.base import PluginContext

    audio = tmp_path / "a.wav"
    audio.write_bytes(b"")

    class _DBSeg:
        def __init__(self, text, start, end):
            self.text = text
            self.start_time = start
            self.end_time = end

    class _Service:
        def get_transcription_segments(self, transcription_id):
            # Word-level timings give one segment per character for Cantonese
            return [_DBSeg("今", 0, 100), _DBSeg("日", 100, 200), _DBSeg("好。", 200, 300)]

        def replace_transcription_segments(self, tid, segs):
            pass

    class _Options:
        word_level_timings = True
        language = "yue"

    class _Task:
        transcription_options = _Options()
        file_path = str(audio)
        original_file_path = str(audio)

    import buzz.whisper_audio as wa
    monkeypatch.setattr(wa, "load_audio", lambda path: b"audio")

    transcripts = []

    def transcribe_any(func, **kw):
        transcripts.append(func(kw.get("audio")))
        return types.SimpleNamespace(segments=[])

    monkeypatch.setitem(
        sys.modules, "stable_whisper", types.SimpleNamespace(transcribe_any=transcribe_any)
    )

    ctx = PluginContext(
        config={}, transcription_service=_Service(), settings=None,
        logger=logging.getLogger("test"),
    )
    resizer.TranscriptResizerPlugin().on_complete("tid", _Task(), [], ctx)

    segment = transcripts[0]["segments"][0]
    assert segment["text"] == "今日好。"
    assert [word["word"] for word in segment["words"]] == ["今", "日", "好。"]


@pytest.mark.parametrize("language", ["yue", "zh"])
def test_transcript_resizer_keeps_spaces_in_translations(tmp_path, monkeypatch, language):
    import logging
    import sys
    import types

    import buzz.whisper_audio as wa
    from buzz.plugins.base import PluginContext
    from buzz.plugins.transcript_resizer import plugin as resizer
    from buzz.transcriber.transcriber import Task, TranscriptionOptions

    audio = tmp_path / "a.wav"
    audio.write_bytes(b"")
    segments = [
        types.SimpleNamespace(text=text, start_time=i * 100, end_time=i * 100 + 100)
        for i, text in enumerate(["It", "is", "good."])
    ]
    transcripts = []

    def transcribe_any(func, **kwargs):
        transcripts.append(func(None))
        return types.SimpleNamespace(segments=[])

    monkeypatch.setattr(wa, "load_audio", lambda path: b"audio")
    monkeypatch.setitem(
        sys.modules, "stable_whisper", types.SimpleNamespace(transcribe_any=transcribe_any)
    )
    ctx = PluginContext(
        config={},
        transcription_service=types.SimpleNamespace(
            get_transcription_segments=lambda transcription_id: segments
        ),
        settings=None,
        logger=logging.getLogger("test"),
    )
    task = types.SimpleNamespace(
        file_path=str(audio),
        original_file_path=str(audio),
        # Language of the audio, the text is in English
        transcription_options=TranscriptionOptions(
            language=language, task=Task.TRANSLATE, word_level_timings=True
        ),
    )

    resizer.TranscriptResizerPlugin().on_complete("tid", task, [], ctx)

    assert transcripts[0]["segments"][0]["text"] == "It is good. "


def test_export_docx_loads():
    from buzz.plugins.loader import load_plugin_from_dir

    plugin = load_plugin_from_dir("buzz/plugins/export_docx")
    assert plugin.metadata.id == "export_docx"
    # The DOCX is built from the standard library; no third-party deps.
    assert plugin.metadata.pip_dependencies == []


def test_export_docx_writes_file(tmp_path):
    import logging
    from buzz.plugins.export_docx import plugin as ed
    from buzz.plugins.base import PluginContext

    class _DBSeg:
        def __init__(self, text, start, end):
            self.text = text
            self.start_time = start
            self.end_time = end

    class _Service:
        def get_transcription_segments(self, transcription_id):
            return [_DBSeg("Hello world.", 0, 1500), _DBSeg("Second part.", 5000, 7000)]

    class _Task:
        file_path = "/tmp/myaudio.wav"
        original_file_path = "/tmp/myaudio.wav"

    ctx = PluginContext(
        config={"output_folder": str(tmp_path), "include_timestamps": False},
        transcription_service=_Service(),
        settings=None,
        logger=logging.getLogger("test"),
    )
    ed.ExportDocxPlugin().on_complete("tid", _Task(), [], ctx)

    out = tmp_path / "myaudio.docx"
    assert out.exists() and out.stat().st_size > 0

    import zipfile

    with zipfile.ZipFile(out) as docx:
        assert "word/document.xml" in docx.namelist()
        document = docx.read("word/document.xml").decode("utf-8")

    assert "myaudio" in document  # heading uses the file stem
    assert "Hello world." in document


@pytest.mark.parametrize(
    "titles, file_names",
    [
        (
            ["First talk", "Q&A: what's next?"],
            ["First talk.docx", "Q&A_ what's next_.docx"],
        ),
        # 100 characters, YouTube's limit, are 300 bytes here. Linux allows 255.
        (["\u8a71" * 100], ["\u8a71" * 66 + ".docx"]),
    ],
)
def test_export_docx_names_url_imports_after_their_title(tmp_path, titles, file_names):
    import logging
    import types
    import zipfile
    from xml.sax.saxutils import escape

    from buzz.plugins.base import PluginContext
    from buzz.plugins.export_docx import plugin as ed

    segment = types.SimpleNamespace(text="Hello.", start_time=0, end_time=100)
    ctx = PluginContext(
        config={"output_folder": str(tmp_path)},
        transcription_service=types.SimpleNamespace(
            get_transcription_segments=lambda transcription_id: [segment]
        ),
        settings=None,
        logger=logging.getLogger("test"),
    )
    for title in titles:
        # Every URL download is saved as "audio.wav" in a folder of its own
        task = types.SimpleNamespace(
            file_path="/tmp/download/audio.wav",
            original_file_path=None,
            display_name=title,
        )
        ed.ExportDocxPlugin().on_complete("tid", task, [], ctx)

    assert sorted(path.name for path in tmp_path.iterdir()) == file_names
    for title, file_name in zip(titles, file_names):
        with zipfile.ZipFile(tmp_path / file_name) as docx:
            document = docx.read("word/document.xml").decode("utf-8")
        assert f">{escape(title)}<" in document


def test_export_docx_joins_cantonese_words_without_spaces(tmp_path):
    import logging
    import types
    import zipfile

    from buzz.plugins.base import PluginContext
    from buzz.plugins.export_docx import plugin as ed
    from buzz.transcriber.transcriber import TranscriptionOptions

    segments = [
        types.SimpleNamespace(text=text, start_time=i * 100, end_time=i * 100 + 100)
        for i, text in enumerate("今日好")
    ]
    ctx = PluginContext(
        config={"output_folder": str(tmp_path)},
        transcription_service=types.SimpleNamespace(
            get_transcription_segments=lambda transcription_id: segments
        ),
        settings=None,
        logger=logging.getLogger("test"),
    )
    task = types.SimpleNamespace(
        file_path="/tmp/a.wav",
        original_file_path="/tmp/a.wav",
        transcription_options=TranscriptionOptions(
            language="yue", word_level_timings=True
        ),
    )
    ed.ExportDocxPlugin().on_complete("tid", task, [], ctx)

    with zipfile.ZipFile(tmp_path / "a.docx") as docx:
        assert "今日好" in docx.read("word/document.xml").decode("utf-8")


def test_plugins_dialog_builds_and_wraps(qtbot):
    from PyQt6.QtCore import Qt
    from buzz.widgets.plugins_dialog.plugins_dialog import PluginsDialog
    from buzz.plugins.base import PluginMetadata

    class _FakePlugin:
        metadata = PluginMetadata(
            id="demo",
            name="Demo Plugin",
            description="A long description " * 20,
        )

    class _FakeManager:
        order = ["demo"]

        def all_plugins_in_order(self):
            return [_FakePlugin()]

        def is_enabled(self, _pid):
            return True

    dialog = PluginsDialog(_FakeManager())
    qtbot.addWidget(dialog)

    assert dialog.list_widget.wordWrap() is True
    assert (
        dialog.list_widget.horizontalScrollBarPolicy()
        == Qt.ScrollBarPolicy.ScrollBarAlwaysOff
    )
    assert dialog.list_widget.count() == 1
    # Default size is ~50% wider than the original 560px.
    assert dialog.width() >= 800


def test_plugins_dialog_unchecks_plugin_when_enable_fails(qtbot, monkeypatch):
    from PyQt6.QtCore import Qt
    from PyQt6.QtWidgets import QMessageBox
    from buzz.widgets.plugins_dialog.plugins_dialog import PluginsDialog
    from buzz.plugins.base import PluginMetadata

    class _FakePlugin:
        metadata = PluginMetadata(id="demo", name="Demo Plugin")

    class _FakeManager:
        order = ["demo"]
        enabled = False

        def all_plugins_in_order(self):
            return [_FakePlugin()]

        def is_enabled(self, _pid):
            return self.enabled

        def needs_dependency_install(self, _pid):
            return True

        def set_enabled(self, _pid, _enabled):
            raise RuntimeError("pip install failed")

    warnings = []
    monkeypatch.setattr(
        QMessageBox, "warning", lambda *args, **kwargs: warnings.append(args)
    )

    dialog = PluginsDialog(_FakeManager())
    qtbot.addWidget(dialog)

    dialog.list_widget.item(0).setCheckState(Qt.CheckState.Checked)

    qtbot.waitUntil(lambda: len(warnings) == 1, timeout=5000)
    assert dialog.list_widget.item(0).checkState() == Qt.CheckState.Unchecked
    assert dialog._progress is None


def test_plugin_gettext_translates(tmp_path, monkeypatch):
    import json

    import buzz.plugins.base as base

    plugin_dir = tmp_path / "p"
    locale_dir = plugin_dir / "locale"
    locale_dir.mkdir(parents=True)
    (locale_dir / "lv_LV.json").write_text(
        json.dumps({"Hello": "Sveiki"}), encoding="utf-8"
    )
    plugin_file = str(plugin_dir / "plugin.py")

    monkeypatch.setattr(base, "_current_locale", lambda: "lv_LV")
    translate = base.plugin_gettext(plugin_file)
    assert translate("Hello") == "Sveiki"
    # Untranslated strings fall through unchanged.
    assert translate("Goodbye") == "Goodbye"


def test_plugin_gettext_falls_back_to_language(tmp_path, monkeypatch):
    import json

    import buzz.plugins.base as base

    plugin_dir = tmp_path / "p"
    locale_dir = plugin_dir / "locale"
    locale_dir.mkdir(parents=True)
    (locale_dir / "lv.json").write_text(
        json.dumps({"Hello": "Sveiki"}), encoding="utf-8"
    )

    monkeypatch.setattr(base, "_current_locale", lambda: "lv_LV")
    translate = base.plugin_gettext(str(plugin_dir / "plugin.py"))
    assert translate("Hello") == "Sveiki"


def test_plugin_gettext_no_locale_dir(tmp_path, monkeypatch):
    import buzz.plugins.base as base

    monkeypatch.setattr(base, "_current_locale", lambda: "lv_LV")
    translate = base.plugin_gettext(str(tmp_path / "plugin.py"))
    assert translate("Anything") == "Anything"


def _eld_plugin():
    from buzz.plugins.enhanced_language_detection import plugin as eld

    return eld.EnhancedLanguageDetectionPlugin()


def _eld_context(config=None):
    import logging
    from buzz.plugins.base import PluginContext

    captured = {}

    class _Service:
        def update_transcription_language(self, tid, language):
            captured["lang"] = (tid, language)

    ctx = PluginContext(
        config=config or {},
        transcription_service=_Service(),
        settings=None,
        logger=logging.getLogger("test"),
    )
    return ctx, captured


class _EldOptions:
    def __init__(self, language):
        self.language = language


class _EldTask:
    def __init__(self, language, file_path="/tmp/a.wav", uid="tid-1"):
        self.transcription_options = _EldOptions(language)
        self.file_path = file_path
        self.uid = uid


def test_enhanced_language_detection_loads():
    plugin = load_plugin_from_dir("buzz/plugins/enhanced_language_detection")
    assert plugin.metadata.id == "enhanced_language_detection"
    keys = [f.key for f in plugin.metadata.config_fields]
    assert "download_tiny_if_missing" in keys


def test_eld_skips_explicit_language(monkeypatch):
    plugin = _eld_plugin()
    ctx, captured = _eld_context()

    # Detection must never be invoked for an explicit, non-default language.
    monkeypatch.setattr(
        plugin, "_resolve_model_path", lambda c: (_ for _ in ()).throw(AssertionError())
    )

    task = _EldTask(language="de")
    plugin.before_transcription(task, ctx)

    assert task.transcription_options.language == "de"
    assert "lang" not in captured


@pytest.mark.parametrize("language", [None, "", "en", "EN"])
def test_eld_detects_when_auto_or_en(monkeypatch, language):
    plugin = _eld_plugin()
    ctx, captured = _eld_context()

    monkeypatch.setattr(plugin, "_resolve_model_path", lambda c: "/fake/model.bin")
    from buzz.transcriber import whisper_cpp

    monkeypatch.setattr(
        whisper_cpp.WhisperCpp, "detect_language", staticmethod(lambda f, m: "fr")
    )

    task = _EldTask(language=language)
    plugin.before_transcription(task, ctx)

    assert task.transcription_options.language == "fr"
    assert captured["lang"] == ("tid-1", "fr")


def test_eld_skips_without_file_path(monkeypatch):
    plugin = _eld_plugin()
    ctx, captured = _eld_context()
    monkeypatch.setattr(
        plugin, "_resolve_model_path", lambda c: (_ for _ in ()).throw(AssertionError())
    )

    task = _EldTask(language=None, file_path=None)
    plugin.before_transcription(task, ctx)

    assert task.transcription_options.language is None
    assert "lang" not in captured


def test_eld_keeps_language_when_no_detection(monkeypatch):
    plugin = _eld_plugin()
    ctx, captured = _eld_context()

    monkeypatch.setattr(plugin, "_resolve_model_path", lambda c: "/fake/model.bin")
    from buzz.transcriber import whisper_cpp

    monkeypatch.setattr(
        whisper_cpp.WhisperCpp, "detect_language", staticmethod(lambda f, m: None)
    )

    task = _EldTask(language=None)
    plugin.before_transcription(task, ctx)

    assert task.transcription_options.language is None
    assert "lang" not in captured


def test_eld_resolve_model_path_picks_largest_skips_custom_lumii(monkeypatch):
    from buzz import model_loader
    from buzz.model_loader import WhisperModelSize

    available = {
        WhisperModelSize.TINY: "/models/tiny.bin",
        WhisperModelSize.SMALL: "/models/small.bin",
        WhisperModelSize.LUMII: "/models/lumii.bin",
        WhisperModelSize.CUSTOM: "/models/custom.bin",
    }

    def fake_path(self):
        return available.get(self.whisper_model_size)

    monkeypatch.setattr(
        model_loader.TranscriptionModel, "get_local_model_path", fake_path
    )

    plugin = _eld_plugin()
    ctx, _ = _eld_context()
    # SMALL outranks TINY; LUMII/CUSTOM are excluded even though available.
    assert plugin._resolve_model_path(ctx) == "/models/small.bin"


def test_eld_resolve_model_path_returns_none_when_download_disabled(monkeypatch):
    from buzz import model_loader

    monkeypatch.setattr(
        model_loader.TranscriptionModel, "get_local_model_path", lambda self: None
    )

    plugin = _eld_plugin()
    ctx, _ = _eld_context(config={"download_tiny_if_missing": False})
    assert plugin._resolve_model_path(ctx) is None


def test_eld_resolve_model_path_downloads_tiny_when_missing(monkeypatch):
    from buzz import model_loader
    from buzz.model_loader import WhisperModelSize

    state = {"downloaded": False}

    def fake_path(self):
        if state["downloaded"] and self.whisper_model_size == WhisperModelSize.TINY:
            return "/models/tiny.bin"
        return None

    class _FakeDownloader:
        def __init__(self, model=None):
            self.model = model

        def run(self):
            state["downloaded"] = True

    monkeypatch.setattr(
        model_loader.TranscriptionModel, "get_local_model_path", fake_path
    )
    monkeypatch.setattr(model_loader, "ModelDownloader", _FakeDownloader)

    plugin = _eld_plugin()
    ctx, _ = _eld_context(config={"download_tiny_if_missing": True})
    assert plugin._resolve_model_path(ctx) == "/models/tiny.bin"
    assert state["downloaded"] is True


def test_before_and_after_hooks(qtbot, isolated_plugins, transcription_service, plugin_settings):
    plugins_dir, _deps, _secrets = isolated_plugins
    _write_plugin(str(plugins_dir / "my_plugin"))

    manager = PluginManager(transcription_service, plugin_settings)
    manager.initialize()
    manager.set_enabled("my_plugin", True)

    class FakeTask:
        file_path = "/tmp/audio.wav"

    task = FakeTask()
    manager.run_before_transcription(task)
    assert task.file_path == "/tmp/audio.wav.processed"

    segments = [Segment(0, 1, "original")]
    result = manager.run_after_transcription(task, segments)
    assert len(result) == 2
    assert result[-1].text == "added"

    manager.remove("my_plugin")


VIEWER_CLOSED_PLUGIN = textwrap.dedent(
    """
    from buzz.plugins.base import BuzzPlugin, PluginMetadata

    CALLS = []

    class ViewerClosedPlugin(BuzzPlugin):
        metadata = PluginMetadata(id="viewer_closed_plugin", name="Viewer closed")

        def on_viewer_closed(self, transcription, modified, context):
            CALLS.append((transcription, modified))
            raise RuntimeError("plugin bug")
    """
)


def test_on_viewer_closed_hook(qtbot, isolated_plugins, transcription_service, plugin_settings):
    plugins_dir, _deps, _secrets = isolated_plugins
    _write_plugin(str(plugins_dir / "viewer_closed_plugin"), VIEWER_CLOSED_PLUGIN)
    # A plugin without the hook is not affected
    _write_plugin(str(plugins_dir / "my_plugin"))

    manager = PluginManager(transcription_service, plugin_settings)
    manager.initialize()
    plugin = manager.plugins["viewer_closed_plugin"]
    calls = __import__(type(plugin).__module__, fromlist=["CALLS"]).CALLS

    transcription = object()
    # Not enabled
    manager.run_on_viewer_closed(transcription, True)
    assert calls == []

    manager.set_enabled("viewer_closed_plugin", True)
    manager.set_enabled("my_plugin", True)
    # The plugin's exception is logged, not raised
    manager.run_on_viewer_closed(transcription, True)
    assert calls == [(transcription, True)]

    manager.remove("viewer_closed_plugin")
    manager.remove("my_plugin")


def test_base_on_viewer_closed_is_a_no_op():
    from buzz.plugins.base import BuzzPlugin

    assert BuzzPlugin().on_viewer_closed(object(), True, None) is None


# ---------------------------------------------------------------------------
# skip_already_transcribed plugin tests
# ---------------------------------------------------------------------------

def _sat_plugin():
    from buzz.plugins.skip_already_transcribed import plugin as sat
    return sat.SkipAlreadyTranscribedPlugin()


def _sat_context(config=None, db_records=None):
    import logging
    from buzz.plugins.base import PluginContext

    # db_records: {filename or url: [db_segment, ...]} where db_segment has .start_time/.end_time/.text
    records = db_records or {}

    class _DBSeg:
        def __init__(self, text, start, end):
            self.text = text
            self.start_time = start
            self.end_time = end

    class _Service:
        def find_completed_transcription_by_filename(self, filename):
            return filename if filename in records else None

        def find_completed_transcription_by_url(self, url):
            return url if url in records else None

        def get_transcription_segments(self, tid):
            return records.get(tid, [])

    ctx = PluginContext(
        config=config or {"check_result_files": True, "check_database": False},
        transcription_service=_Service(),
        settings=None,
        logger=logging.getLogger("test"),
    )
    return ctx


def _sat_db_segment(text, start, end):
    from buzz.db.entity.transcription_segment import TranscriptionSegment

    return TranscriptionSegment(
        start_time=start,
        end_time=end,
        text=text,
        translation="",
        transcription_id="prior",
    )


class _SatTask:
    def __init__(self, file_path="/tmp/audio.mp3", output_directory=None):
        self.file_path = file_path
        self.original_file_path = file_path
        self.output_directory = output_directory


def test_skip_already_transcribed_loads():
    from buzz.plugins.loader import load_plugin_from_dir
    plugin = load_plugin_from_dir("buzz/plugins/skip_already_transcribed")
    assert plugin.metadata.id == "skip_already_transcribed"
    keys = [f.key for f in plugin.metadata.config_fields]
    assert "check_result_files" in keys
    assert "check_database" in keys


def test_sat_returns_none_when_no_files_and_db_disabled(tmp_path):
    plugin = _sat_plugin()
    audio = tmp_path / "audio.mp3"
    audio.write_bytes(b"")
    ctx = _sat_context(config={"check_result_files": True, "check_database": False})
    result = plugin.check_skip(_SatTask(file_path=str(audio)), ctx)
    assert result is None


def _sat_url_task(tmp_path, url="https://www.youtube.com/watch?v=abc123"):
    from buzz.transcriber.transcriber import FileTranscriptionTask

    audio = tmp_path / "audio.wav"
    audio.write_bytes(b"")
    task = _SatTask(file_path=str(audio))
    task.source = FileTranscriptionTask.Source.URL_IMPORT
    task.url = url
    return task


def test_sat_ignores_result_files_for_url_imports(tmp_path):
    plugin = _sat_plugin()
    task = _sat_url_task(tmp_path)
    (tmp_path / "audio (transcribed on 01-Jan-2024 12-00-00).txt").write_text(
        "Unrelated.", encoding="utf-8"
    )

    ctx = _sat_context(config={"check_result_files": True, "check_database": True})
    assert plugin.check_skip(task, ctx) is None


def test_sat_skips_url_import_on_db_record_with_same_url(tmp_path):
    plugin = _sat_plugin()
    task = _sat_url_task(tmp_path)
    segment = _sat_db_segment("From URL.", 0, 1500)

    ctx = _sat_context(
        config={"check_result_files": False, "check_database": True},
        db_records={
            "audio.wav": [segment],
            "https://www.youtube.com/watch?v=abc123": [segment],
        },
    )
    result = plugin.check_skip(task, ctx)
    assert result is not None
    assert len(result) == 1
    assert result[0].text == "From URL."
    assert result[0].end == 1500


def test_sat_copies_whole_segments_from_db_record(
    tmp_path, transcription_dao, transcription_service
):
    from buzz.db.entity.transcription import Transcription

    prior, skipped = uuid.uuid4(), uuid.uuid4()
    for transcription_id in (prior, skipped):
        transcription_dao.insert(
            Transcription(
                id=str(transcription_id),
                file="/music/audio.mp3",
                status="queued",
                time_queued="2023-01-01T00:00:00",
                task="TRANSCRIBE",
                model_type="WHISPER",
            )
        )
    segments = [
        Segment(
            start=0,
            end=1500,
            text="Hello.",
            translation="Hola.",
            speaker="Anna",
            metadata=[{"Note": "ok"}],
        ),
        Segment(start=1500, end=2000, text="Bye."),
    ]
    transcription_service.update_transcription_as_completed(prior, segments)

    ctx = _sat_context(config={"check_result_files": False, "check_database": True})
    ctx.transcription_service = transcription_service
    task = _SatTask(file_path=str(tmp_path / "audio.mp3"))
    result = _sat_plugin().check_skip(task, ctx)
    assert result == segments

    transcription_service.update_transcription_as_skipped(skipped, result)
    saved = transcription_service.get_transcription_segments(skipped)
    assert [(s.speaker, s.translation, s.metadata) for s in saved] == [
        ("Anna", "Hola.", '[{"Note": "ok"}]'),
        ("", "", "[]"),
    ]


def test_sat_url_import_ignores_db_record_matching_only_filename(tmp_path):
    plugin = _sat_plugin()
    task = _sat_url_task(tmp_path)

    class _DBSeg:
        text = "Unrelated."
        start_time = 0
        end_time = 1000

    ctx = _sat_context(
        config={"check_result_files": False, "check_database": True},
        db_records={"audio.wav": [_DBSeg()]},
    )
    assert plugin.check_skip(task, ctx) is None


def test_sat_url_import_skips_db_check_when_disabled(tmp_path):
    plugin = _sat_plugin()
    task = _sat_url_task(tmp_path)

    class _DBSeg:
        text = "From URL."
        start_time = 0
        end_time = 1000

    ctx = _sat_context(
        config={"check_result_files": True, "check_database": False},
        db_records={"https://www.youtube.com/watch?v=abc123": [_DBSeg()]},
    )
    assert plugin.check_skip(task, ctx) is None


def test_sat_skips_on_txt_file(tmp_path):
    plugin = _sat_plugin()
    audio = tmp_path / "audio.mp3"
    audio.write_bytes(b"")
    txt = tmp_path / "audio (transcribed on 01-Jan-2024 12-00-00).txt"
    txt.write_text("Hello world.", encoding="utf-8")

    ctx = _sat_context(config={"check_result_files": True, "check_database": False})
    result = plugin.check_skip(_SatTask(file_path=str(audio)), ctx)
    assert result is not None
    assert len(result) == 1
    assert result[0].text == "Hello world."
    assert result[0].start == 0
    assert result[0].end == 0


@pytest.mark.parametrize("encoding", ["utf-16-le", "utf-16-be", "utf-32-le", "utf-32-be"])
def test_sat_prefers_unicode_subtitles_with_a_bom_over_plain_text(tmp_path, encoding):
    audio = tmp_path / "talk.wav"
    audio.touch()
    audio.with_suffix(".txt").write_text("Untimed copy", encoding="utf-8")
    audio.with_suffix(".srt").write_bytes(
        (
            "\ufeff1\r\n00:00:01,001 --> 00:00:03,500\r\nCafé\r\n\r\n"
            "2\r\n00:00:04,000 --> 00:00:06,000\r\n東京 🎬\r\n"
        ).encode(encoding)
    )

    assert _sat_plugin().check_skip(_SatTask(str(audio)), _sat_context()) == [
        Segment(1001, 3500, "Café"),
        Segment(4000, 6000, "東京 🎬"),
    ]


def test_sat_ignores_a_utf8_bom_in_text_results(tmp_path):
    audio = tmp_path / "talk.wav"
    audio.touch()
    result = audio.with_suffix(".txt")
    result.write_text("Café", encoding="utf-8-sig")
    task = _SatTask(str(audio))
    plugin = _sat_plugin()
    assert plugin.check_skip(task, _sat_context()) == [Segment(0, 0, "Café")]

    result.write_text("", encoding="utf-8-sig")
    assert plugin.check_skip(task, _sat_context()) is None


def test_sat_falls_back_to_text_after_truncated_utf16(tmp_path):
    audio = tmp_path / "talk.wav"
    audio.touch()
    audio.with_suffix(".srt").write_bytes(b"\xff\xfe1")
    audio.with_suffix(".txt").write_text("Fallback", encoding="utf-8")
    assert _sat_plugin().check_skip(_SatTask(str(audio)), _sat_context()) == [
        Segment(0, 0, "Fallback")
    ]


def test_sat_skips_on_srt_file(tmp_path):
    plugin = _sat_plugin()
    audio = tmp_path / "lecture.mp3"
    audio.write_bytes(b"")
    srt = tmp_path / "lecture (transcribed on 01-Jan-2024 12-00-00).srt"
    srt.write_text(
        "1\n00:00:01,000 --> 00:00:03,500\nHello there.\n\n"
        "2\n00:00:04,000 --> 00:00:06,000\nGeneral Kenobi.\n\n",
        encoding="utf-8",
    )

    ctx = _sat_context(config={"check_result_files": True, "check_database": False})
    result = plugin.check_skip(_SatTask(file_path=str(audio)), ctx)
    assert result is not None
    assert len(result) == 2
    assert result[0].text == "Hello there."
    assert result[0].start == 1000
    assert result[0].end == 3500
    assert result[1].text == "General Kenobi."
    assert result[1].start == 4000


@pytest.mark.parametrize("encoding", ["utf-8", "utf-16"])
def test_sat_skips_on_vtt_file(tmp_path, encoding):
    plugin = _sat_plugin()
    audio = tmp_path / "talk.mp3"
    audio.write_bytes(b"")
    vtt = tmp_path / "talk (transcribed on 01-Jan-2024 12-00-00).vtt"
    vtt.write_text(
        "WEBVTT\n\n"
        "00:00:00.500 --> 00:00:02.000\nFirst line.\n\n"
        "00:00:03.000 --> 00:00:05.000\nSecond line.\n\n",
        encoding=encoding,
    )

    ctx = _sat_context(config={"check_result_files": True, "check_database": False})
    result = plugin.check_skip(_SatTask(file_path=str(audio)), ctx)
    assert result is not None
    assert len(result) == 2
    assert result[0].text == "First line."
    assert result[0].start == 500
    assert result[1].text == "Second line."
    assert result[1].start == 3000


def test_sat_reads_timing_arrow_as_vtt_cue_text(tmp_path):
    audio = tmp_path / "lecture.wav"
    audio.touch()
    audio.with_suffix(".vtt").write_text(
        "WEBVTT\n\n"
        "00:00:00.000 --> 00:00:01.000\nA --&gt; B; literal --&amp;gt;\n\n"
        "00:00:02.000 --> 00:00:03.000\nDone\n",
        encoding="utf-8",
    )

    assert _sat_plugin().check_skip(_SatTask(str(audio)), _sat_context()) == [
        Segment(0, 1000, "A --> B; literal --&gt;"),
        Segment(2000, 3000, "Done"),
    ]


def test_sat_reads_vtt_timestamps_without_hours(tmp_path):
    audio = tmp_path / "talk.wav"
    audio.touch()
    audio.with_suffix(".vtt").write_text(
        "WEBVTT\n\n"
        "00:00.000 --> 00:12.480\nFirst line.\n\n"
        "59:59.500 --> 01:00:01.000\nSecond line.\n",
        encoding="utf-8",
    )

    result = _sat_plugin().check_skip(_SatTask(str(audio)), _sat_context())
    assert result == [
        Segment(0, 12480, "First line."),
        Segment(3599500, 3601000, "Second line."),
    ]


def test_sat_keeps_millisecond_timestamps_from_result_files(tmp_path):
    plugin = _sat_plugin()
    # 1.001 s, 2.01 s and 4.02 s are not exact in binary floating point, so
    # int(seconds * 1000) would read them as 1000, 2009 and 4019 ms
    srt_audio = tmp_path / "lecture.mp3"
    srt_audio.write_bytes(b"")
    (tmp_path / "lecture (transcribed on 01-Jan-2024 12-00-00).srt").write_text(
        "1\n00:00:02,010 --> 00:00:04,020\nHello there.\n\n",
        encoding="utf-8",
    )
    vtt_audio = tmp_path / "talk.mp3"
    vtt_audio.write_bytes(b"")
    (tmp_path / "talk (transcribed on 01-Jan-2024 12-00-00).vtt").write_text(
        "WEBVTT\n\n00:00:01.001 --> 00:00:04.020\nFirst line.\n\n",
        encoding="utf-8",
    )

    ctx = _sat_context(config={"check_result_files": True, "check_database": False})
    srt_result = plugin.check_skip(_SatTask(file_path=str(srt_audio)), ctx)
    assert (srt_result[0].start, srt_result[0].end) == (2010, 4020)
    vtt_result = plugin.check_skip(_SatTask(file_path=str(vtt_audio)), ctx)
    assert (vtt_result[0].start, vtt_result[0].end) == (1001, 4020)


@pytest.mark.parametrize(
    "extension, content",
    [
        (".srt", "1\n00:00:01,000 --> 00:00:03,000\nFrom subtitles.\n"),
        (".vtt", "WEBVTT\n\n00:00:01.000 --> 00:00:03.000\nFrom subtitles.\n"),
    ],
)
@pytest.mark.parametrize("subtitles_in_output_directory", [False, True])
def test_sat_prefers_subtitles_over_text_file(
    tmp_path, extension, content, subtitles_in_output_directory
):
    audio = tmp_path / "talk.mp3"
    audio.touch()
    audio.with_suffix(".txt").write_text("From text file.", encoding="utf-8")
    output_directory = tmp_path / "output"
    output_directory.mkdir()
    subtitles_dir = output_directory if subtitles_in_output_directory else tmp_path
    (subtitles_dir / f"talk{extension}").write_text(content, encoding="utf-8")

    task = _SatTask(str(audio), output_directory=str(output_directory))
    result = _sat_plugin().check_skip(task, _sat_context())
    assert result == [Segment(1000, 3000, "From subtitles.")]


def test_sat_uses_text_file_when_subtitles_have_no_cues(tmp_path):
    audio = tmp_path / "talk.mp3"
    audio.touch()
    audio.with_suffix(".srt").write_text("", encoding="utf-8")
    audio.with_suffix(".txt").write_text("From text file.", encoding="utf-8")

    result = _sat_plugin().check_skip(_SatTask(str(audio)), _sat_context())
    assert result == [Segment(0, 0, "From text file.")]


def test_sat_splits_cues_separated_by_blank_lines_with_spaces(tmp_path):
    audio = tmp_path / "talk.mp3"
    audio.touch()
    audio.with_suffix(".srt").write_text(
        "1\n00:00:01,000 --> 00:00:03,500\nFirst line.\n \t\n"
        "2\n00:00:04,000 --> 00:00:06,000\nSecond line.\n",
        encoding="utf-8",
    )

    result = _sat_plugin().check_skip(_SatTask(str(audio)), _sat_context())
    assert result == [
        Segment(1000, 3500, "First line."),
        Segment(4000, 6000, "Second line."),
    ]


def test_sat_splits_vtt_cues_separated_by_blank_lines_with_spaces(tmp_path):
    audio = tmp_path / "talk.mp3"
    audio.touch()
    audio.with_suffix(".vtt").write_text(
        "WEBVTT\n \n"
        "00:00:01.000 --> 00:00:03.000\nFirst line.\n \t\n"
        "cue-2\n00:00:03.500 --> 00:00:05.000\nSecond line.\n",
        encoding="utf-8",
    )

    result = _sat_plugin().check_skip(_SatTask(str(audio)), _sat_context())
    assert result == [
        Segment(1000, 3000, "First line."),
        Segment(3500, 5000, "Second line."),
    ]


@pytest.mark.parametrize(
    "extension, content",
    [
        (
            ".srt",
            "1\n00:00:01,000 --> 00:00:03,000\nFirst line.\n \t\nStill first.\n\n"
            "2\n00:00:03,500 --> 00:00:05,000\nSecond line.\n",
        ),
        (
            ".vtt",
            "WEBVTT\n\n"
            "00:00:01.000 --> 00:00:03.000\nFirst line.\n \t\nStill first.\n\n"
            "00:00:03.500 --> 00:00:05.000\nSecond line.\n",
        ),
    ],
)
def test_sat_keeps_cue_text_after_line_with_only_spaces(tmp_path, extension, content):
    audio = tmp_path / "talk.mp3"
    audio.touch()
    audio.with_suffix(extension).write_text(content, encoding="utf-8")

    result = _sat_plugin().check_skip(_SatTask(str(audio)), _sat_context())
    assert result == [
        Segment(1000, 3000, "First line.\n \t\nStill first."),
        Segment(3500, 5000, "Second line."),
    ]


@pytest.mark.parametrize(
    "extension, content",
    [
        (
            ".vtt",
            "WEBVTT\n\n"
            "00:01.000 --> 00:03.000\nFirst.\n\n"
            "cue-2\n00:03.500\t-->  00:05.000 align:start\nSecond.\n \t\n"
            "00:05.500  -->\t00:07.000\nThird.\n",
        ),
        (
            ".srt",
            "1\n00:00:01,000 --> 00:00:03,000\nFirst.\n\n"
            "2\n00:00:03,500\t-->  00:00:05,000\nSecond.\n \t\n"
            "3\n00:00:05,500  -->\t00:00:07,000\nThird.\n",
        ),
    ],
)
def test_sat_reads_tabs_and_spaces_around_cue_arrow(tmp_path, extension, content):
    audio = tmp_path / "talk.mp3"
    audio.touch()
    audio.with_suffix(extension).write_text(content, encoding="utf-8")

    result = _sat_plugin().check_skip(_SatTask(str(audio)), _sat_context())
    assert result == [
        Segment(1000, 3000, "First."),
        Segment(3500, 5000, "Second."),
        Segment(5500, 7000, "Third."),
    ]


def test_sat_reads_vtt_cues_with_identifiers(tmp_path):
    audio = tmp_path / "talk.mp3"
    audio.touch()
    audio.with_suffix(".vtt").write_text(
        "WEBVTT\n\n"
        "NOTE Example comment\n00:00:00.000 --> 00:09:00.000\n"
        "Do not parse this as a cue identifier.\n\n"
        "cue-1\n00:00:01.000 --> 00:00:03.000\nFirst line.\n\n"
        "2\n00:00:03.500 --> 00:00:05.000 align:start\nSecond line.\n\n"
        "00:00:05.500 --> 00:00:07.000\nThird line.\n",
        encoding="utf-8",
    )

    result = _sat_plugin().check_skip(_SatTask(str(audio)), _sat_context())
    assert result == [
        Segment(1000, 3000, "First line."),
        Segment(3500, 5000, "Second line."),
        Segment(5500, 7000, "Third line."),
    ]


def test_sat_skips_on_srt_file_with_brackets_in_name(tmp_path):
    plugin = _sat_plugin()
    audio = tmp_path / "Interview [Part 1].mp3"
    audio.write_bytes(b"")
    srt = tmp_path / "Interview [Part 1] (transcribed on 01-Jan-2024 12-00-00).srt"
    srt.write_text(
        "1\n00:00:01,000 --> 00:00:03,500\nHello there.\n\n",
        encoding="utf-8",
    )

    ctx = _sat_context(config={"check_result_files": True, "check_database": False})
    result = plugin.check_skip(_SatTask(file_path=str(audio)), ctx)
    assert result is not None
    assert result[0].text == "Hello there."


@pytest.mark.parametrize(
    "stem",
    [
        "plain",
        "Interview [Part 1]",
        "[2024] Talk",
        "Interview (Part 1)",
        "(2024) Talk",
        "what?",
        "a*b",
        "Episode 3: Pilot",
        'say "hi"',
        "ends.",
        "ends ",
        "con",
        "talk_speech",
    ],
)
def test_sat_finds_result_file_written_by_get_output_file_path(tmp_path, stem):
    from buzz.model_loader import TranscriptionModel
    from buzz.transcriber.transcriber import (
        OutputFormat,
        Task,
        get_output_file_path,
    )

    # The media file itself is not needed, so names invalid on Windows still work
    audio = tmp_path / f"{stem}.mp3"
    srt = get_output_file_path(
        str(audio),
        Task.TRANSCRIBE,
        None,
        TranscriptionModel(),
        OutputFormat.SRT,
        export_file_name_template="{{ input_file_name }} ({{ task }}d on {{ date_time }})",
    )
    with open(srt, "w", encoding="utf-8") as f:
        f.write("1\n00:00:01,000 --> 00:00:03,500\nHello there.\n\n")

    plugin = _sat_plugin()
    ctx = _sat_context(config={"check_result_files": True, "check_database": False})
    result = plugin.check_skip(_SatTask(file_path=str(audio)), ctx)
    assert result is not None
    assert result[0].text == "Hello there."


@pytest.mark.parametrize("other_stem", ["episode10", "episode1 extended", "episode1-b"])
def test_sat_ignores_result_file_of_another_media_file(tmp_path, other_stem):
    from buzz.model_loader import TranscriptionModel
    from buzz.transcriber.transcriber import (
        OutputFormat,
        Task,
        get_output_file_path,
    )

    srt = get_output_file_path(
        str(tmp_path / f"{other_stem}.mp3"),
        Task.TRANSCRIBE,
        None,
        TranscriptionModel(),
        OutputFormat.SRT,
    )
    with open(srt, "w", encoding="utf-8") as f:
        f.write("1\n00:00:01,000 --> 00:00:03,500\nHello there.\n\n")

    audio = tmp_path / "episode1.mp3"
    audio.write_bytes(b"")

    plugin = _sat_plugin()
    ctx = _sat_context(config={"check_result_files": True, "check_database": False})
    assert plugin.check_skip(_SatTask(file_path=str(audio)), ctx) is None


def test_sat_skips_on_result_file_named_like_media_file(tmp_path):
    plugin = _sat_plugin()
    audio = tmp_path / "episode1.mp3"
    audio.write_bytes(b"")
    (tmp_path / "episode1.txt").write_text("Hello world.", encoding="utf-8")

    ctx = _sat_context(config={"check_result_files": True, "check_database": False})
    result = plugin.check_skip(_SatTask(file_path=str(audio)), ctx)
    assert result is not None
    assert result[0].text == "Hello world."


def test_sat_returns_none_when_result_files_disabled(tmp_path):
    plugin = _sat_plugin()
    audio = tmp_path / "audio.mp3"
    audio.write_bytes(b"")
    (tmp_path / "audio.txt").write_text("Hello world.", encoding="utf-8")

    ctx = _sat_context(config={"check_result_files": False, "check_database": False})
    result = plugin.check_skip(_SatTask(file_path=str(audio)), ctx)
    assert result is None


def test_sat_skips_on_db_record(tmp_path):
    plugin = _sat_plugin()
    audio = tmp_path / "audio.mp3"
    audio.write_bytes(b"")

    ctx = _sat_context(
        config={"check_result_files": False, "check_database": True},
        db_records={"audio.mp3": [_sat_db_segment("From DB.", 0, 2000)]},
    )
    result = plugin.check_skip(_SatTask(file_path=str(audio)), ctx)
    assert result is not None
    assert len(result) == 1
    assert result[0].text == "From DB."
    assert result[0].start == 0
    assert result[0].end == 2000


def test_sat_no_skip_when_db_returns_none(tmp_path):
    plugin = _sat_plugin()
    audio = tmp_path / "audio.mp3"
    audio.write_bytes(b"")

    ctx = _sat_context(
        config={"check_result_files": False, "check_database": True},
        db_records={},
    )
    result = plugin.check_skip(_SatTask(file_path=str(audio)), ctx)
    assert result is None


def test_sat_result_files_checked_before_db(tmp_path):
    """Result file check wins if both options are enabled."""
    plugin = _sat_plugin()
    audio = tmp_path / "audio.mp3"
    audio.write_bytes(b"")
    (tmp_path / "audio (transcribed on 01-Jan-2024 12-00-00).txt").write_text(
        "From file.", encoding="utf-8"
    )

    class _DBSeg:
        text = "From DB."
        start_time = 0
        end_time = 1000

    ctx = _sat_context(
        config={"check_result_files": True, "check_database": True},
        db_records={"audio.mp3": [_DBSeg()]},
    )
    result = plugin.check_skip(_SatTask(file_path=str(audio)), ctx)
    assert result is not None
    assert result[0].text == "From file."


def test_sat_strips_speech_suffix(tmp_path):
    """Files with _speech suffix (post speech-extraction) match by original stem."""
    plugin = _sat_plugin()
    audio = tmp_path / "audio_speech.mp3"
    audio.write_bytes(b"")
    (tmp_path / "audio (transcribed on 01-Jan-2024 12-00-00).txt").write_text(
        "From file.", encoding="utf-8"
    )

    ctx = _sat_context(config={"check_result_files": True, "check_database": False})
    result = plugin.check_skip(_SatTask(file_path=str(audio)), ctx)
    assert result is not None
    assert result[0].text == "From file."


def test_sat_prefers_result_file_with_speech_suffix(tmp_path):
    """The result of "talk.mp3" must not be taken for the one of "talk_speech.mp3"."""
    (tmp_path / "talk.txt").write_text("Whole talk.", encoding="utf-8")
    (tmp_path / "talk_speech.srt").write_text(
        "1\n00:00:01,000 --> 00:00:03,500\nOnly the speech.\n\n", encoding="utf-8"
    )

    ctx = _sat_context(config={"check_result_files": True, "check_database": False})
    task = _SatTask(file_path=str(tmp_path / "talk_speech.mp3"))
    result = _sat_plugin().check_skip(task, ctx)
    assert result is not None
    assert result[0].text == "Only the speech."


def test_sat_run_check_skip_integration(qtbot, isolated_plugins, transcription_service, plugin_settings, tmp_path):
    """Manager.run_check_skip calls through to the plugin."""
    from buzz.plugins.manager import PluginManager
    from buzz.plugins import loader

    plugins_dir, _deps, _secrets = isolated_plugins

    import shutil
    sat_src = "buzz/plugins/skip_already_transcribed"
    shutil.copytree(sat_src, str(plugins_dir / "skip_already_transcribed"))

    audio = tmp_path / "audio.mp3"
    audio.write_bytes(b"")
    (tmp_path / "audio (transcribed on 01-Jan-2024 12-00-00).txt").write_text(
        "Existing transcript.", encoding="utf-8"
    )

    manager = PluginManager(transcription_service, plugin_settings)
    manager.initialize()
    manager.set_enabled("skip_already_transcribed", True)
    manager.set_config("skip_already_transcribed", {"check_result_files": True, "check_database": False})

    task = _SatTask(file_path=str(audio))
    should_skip, segments = manager.run_check_skip(task)

    assert should_skip is True
    assert len(segments) == 1
    assert segments[0].text == "Existing transcript."

    manager.remove("skip_already_transcribed")



class TestExportFilePath:
    @staticmethod
    def _path(folder, extension=".docx", **kwargs):
        import types

        from buzz.plugins.base import export_file_path

        values = {
            "file_path": "/tmp/download/audio.wav",
            "original_file_path": None,
            **kwargs,
        }
        return export_file_path(types.SimpleNamespace(**values), str(folder), extension)

    def test_adds_media_id_when_title_is_taken(self, tmp_path):
        first = self._path(tmp_path, display_name="Live", media_id="abc")
        assert first == str(tmp_path / "Live.docx")
        (tmp_path / "Live.docx").touch()

        second = self._path(tmp_path, display_name="Live", media_id="x/y")
        assert second == str(tmp_path / "Live [x_y].docx")

    def test_long_title_and_id_fit_in_a_file_name(self, tmp_path):
        title = "\u8a71" * 100
        (tmp_path / f"{'\u8a71' * 66}.summary.txt").touch()

        path = self._path(
            tmp_path, ".summary.txt", display_name=title, media_id="i" * 100
        )

        assert path.endswith(f" [{'i' * 40}].summary.txt")
        with open(path, "w"):
            pass

    def test_keeps_title_without_media_id(self, tmp_path):
        (tmp_path / "Live.docx").touch()
        assert self._path(tmp_path, display_name="Live") == str(tmp_path / "Live.docx")

    def test_local_files_replace_the_earlier_file(self, tmp_path):
        (tmp_path / "talk.docx").touch()
        path = self._path(tmp_path, file_path="/media/talk.mp3", media_id=None)
        assert path == str(tmp_path / "talk.docx")
