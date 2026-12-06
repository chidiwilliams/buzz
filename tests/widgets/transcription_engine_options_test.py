"""Plugin transcription engines in the transcription option widgets."""

import pytest

from buzz.model_loader import ModelType, TranscriptionModel, WhisperModelSize
from buzz.plugins import engines
from buzz.transcriber.transcriber import (
    FileTranscriptionOptions,
    Task,
    TranscriptionOptions,
)
from buzz.widgets.model_type_combo_box import ModelTypeComboBox
from buzz.widgets.transcriber.file_transcription_form_widget import (
    FileTranscriptionFormWidget,
)
from buzz.widgets.transcriber.transcription_options_group_box import (
    TranscriptionOptionsGroupBox,
)
from tests.plugins.transcription_engines_test import (  # noqa: F401 - fixture
    ENGINE_KEY,
    fake_engine,
)


def _whisper_options():
    return TranscriptionOptions(
        model=TranscriptionModel(
            model_type=ModelType.WHISPER, whisper_model_size=WhisperModelSize.TINY
        ),
        language="en",
    )


def _engine_index(combo):
    for index in range(combo.count()):
        if combo.itemData(index) == (ModelType.PLUGIN, ENGINE_KEY):
            return index
    return -1


def _select_engine(widget):
    combo = widget.model_type_combo_box
    index = _engine_index(combo)
    assert index >= 0
    combo.setCurrentIndex(index)


def _row_visible(widget, field):
    return widget.form_layout.isRowVisible(field)


def test_model_type_combo_box_lists_plugin_engines(qtbot, fake_engine):
    combo = ModelTypeComboBox(
        plugin_engines=engines.list_engines(),
        default_model=ModelType.PLUGIN,
        default_engine_key=ENGINE_KEY,
    )
    qtbot.add_widget(combo)
    assert combo.itemText(combo.count() - 1) == "Fake Engine"
    assert combo.current_model_type() == ModelType.PLUGIN
    assert combo.current_engine_key() == ENGINE_KEY

    emitted = []
    combo.changed.connect(emitted.append)
    combo.setCurrentIndex(0)
    assert emitted == [ModelType.WHISPER_CPP]
    assert combo.current_engine_key() is None


def test_group_box_shows_engine_rows(qtbot, fake_engine):
    widget = TranscriptionOptionsGroupBox(default_transcription_options=_whisper_options())
    qtbot.add_widget(widget)
    assert not _row_visible(widget, widget.plugin_model_combo_box)
    assert not _row_visible(widget, widget.plugin_language_combo_box)
    assert not _row_visible(widget, widget.plugin_options_widget)

    changes = []
    widget.transcription_options_changed.connect(changes.append)
    _select_engine(widget)

    options = widget.transcription_options
    assert options.model.model_type == ModelType.PLUGIN
    assert options.model.plugin_engine_id == ENGINE_KEY
    assert options.model.plugin_model_id == "small"
    assert changes

    assert _row_visible(widget, widget.plugin_model_combo_box)
    assert _row_visible(widget, widget.plugin_language_combo_box)
    assert _row_visible(widget, widget.plugin_options_widget)
    assert not _row_visible(widget, widget.languages_combo_box)
    assert not _row_visible(widget, widget.whisper_model_size_combo_box)
    assert not _row_visible(widget, widget.openai_access_token_edit)
    # FakeEngine supports translation
    assert _row_visible(widget, widget.tasks_combo_box)

    # "small" supports English only; "en" stays selected
    languages = [
        widget.plugin_language_combo_box.itemData(i)
        for i in range(widget.plugin_language_combo_box.count())
    ]
    assert languages == ["", "en"]
    assert options.language == "en"
    assert options.plugin_options == {"beam": 5, "mode": "fast"}
    assert widget.plugin_options_layout.rowCount() == 2


def test_group_box_model_change_updates_languages_and_remembers(qtbot, fake_engine):
    widget = TranscriptionOptionsGroupBox(default_transcription_options=_whisper_options())
    qtbot.add_widget(widget)
    _select_engine(widget)

    combo = widget.plugin_model_combo_box
    combo.setCurrentIndex(combo.findData("large"))
    assert widget.transcription_options.model.plugin_model_id == "large"
    labels = [
        widget.plugin_language_combo_box.itemText(i)
        for i in range(widget.plugin_language_combo_box.count())
    ]
    assert "Example" in labels

    language_combo = widget.plugin_language_combo_box
    language_combo.setCurrentIndex(language_combo.findData("xx"))
    assert widget.transcription_options.language == "xx"

    saved = engines.load_saved_options(ENGINE_KEY)
    assert saved["__model_id__"] == "large"
    assert saved["__language__"] == "xx"

    # A new dialog for the same engine opens with the remembered choices
    options = _whisper_options()
    options.model = TranscriptionModel(
        model_type=ModelType.PLUGIN, plugin_engine_id=ENGINE_KEY
    )
    options.language = "xx"
    second = TranscriptionOptionsGroupBox(default_transcription_options=options)
    qtbot.add_widget(second)
    assert second.transcription_options.model.plugin_model_id == "large"
    assert second.transcription_options.language == "xx"


def test_group_box_option_changes_are_saved(qtbot, fake_engine):
    widget = TranscriptionOptionsGroupBox(default_transcription_options=_whisper_options())
    qtbot.add_widget(widget)
    _select_engine(widget)

    option, editor = widget._plugin_option_editors["beam"]
    editor.setValue(9)
    assert widget.transcription_options.plugin_options["beam"] == 9
    assert engines.load_saved_options(ENGINE_KEY)["beam"] == 9

    option, editor = widget._plugin_option_editors["mode"]
    editor.setCurrentIndex(editor.findData("slow"))
    assert widget.transcription_options.plugin_options["mode"] == "slow"

    # Switching away and back keeps the remembered values
    widget.model_type_combo_box.setCurrentIndex(0)
    assert widget.transcription_options.model.model_type != ModelType.PLUGIN
    assert not _row_visible(widget, widget.plugin_options_widget)
    _select_engine(widget)
    assert widget.transcription_options.plugin_options == {"beam": 9, "mode": "slow"}


def test_group_box_hides_task_without_translation(qtbot, fake_engine):
    fake_engine.supports_translation = False
    widget = TranscriptionOptionsGroupBox(default_transcription_options=_whisper_options())
    qtbot.add_widget(widget)
    _select_engine(widget)
    assert not _row_visible(widget, widget.tasks_combo_box)
    assert not widget.advanced_settings_dialog.initial_prompt_text_edit.isEnabled()


def test_group_box_hides_language_when_engine_has_none(qtbot, fake_engine):
    fake_engine.languages = lambda model_id, context: None
    widget = TranscriptionOptionsGroupBox(default_transcription_options=_whisper_options())
    qtbot.add_widget(widget)
    _select_engine(widget)
    assert not _row_visible(widget, widget.plugin_language_combo_box)
    assert widget.transcription_options.language is None


def test_group_box_falls_back_when_engine_is_gone(qtbot):
    options = TranscriptionOptions(
        model=TranscriptionModel(
            model_type=ModelType.PLUGIN, plugin_engine_id="missing/engine"
        ),
        task=Task.TRANSCRIBE,
    )
    widget = TranscriptionOptionsGroupBox(default_transcription_options=options)
    qtbot.add_widget(widget)
    model = widget.transcription_options.model
    assert model.model_type != ModelType.PLUGIN
    assert widget.model_type_combo_box.current_model_type() == model.model_type


def test_group_box_lists_live_engines_for_recording(qtbot, fake_engine):
    fake_engine.supports_live_transcription = False
    widget = TranscriptionOptionsGroupBox(
        default_transcription_options=_whisper_options(), show_recording_settings=True
    )
    qtbot.add_widget(widget)
    combo = widget.model_type_combo_box
    assert _engine_index(combo) == -1


@pytest.mark.parametrize("supported", [True, False])
def test_form_widget_word_level_timings_follows_engine(qtbot, fake_engine, supported):
    fake_engine.supports_word_level_timings = supported
    options = _whisper_options()
    options.model = TranscriptionModel(
        model_type=ModelType.PLUGIN, plugin_engine_id=ENGINE_KEY
    )
    widget = FileTranscriptionFormWidget(
        transcription_options=options,
        file_transcription_options=FileTranscriptionOptions(),
    )
    qtbot.add_widget(widget)
    assert widget.word_level_timings_checkbox.isHidden() == (not supported)


def test_group_box_resets_translate_for_engines_without_translation(qtbot, fake_engine):
    fake_engine.supports_translation = False
    options = _whisper_options()
    options.task = Task.TRANSLATE
    widget = TranscriptionOptionsGroupBox(default_transcription_options=options)
    qtbot.add_widget(widget)
    assert widget.transcription_options.task == Task.TRANSLATE

    _select_engine(widget)
    assert widget.transcription_options.task == Task.TRANSCRIBE
    assert widget.tasks_combo_box.currentIndex() == widget.tasks_combo_box.tasks.index(
        Task.TRANSCRIBE
    )
