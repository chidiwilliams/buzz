"""Custom Whisper.cpp models in Preferences and in the transcription model selector."""

import os

import pytest
from PyQt6.QtWidgets import QFileDialog, QInputDialog, QMessageBox

from buzz import model_loader
from buzz.model_loader import ModelType, TranscriptionModel, WhisperModelSize
from buzz.settings import whisper_cpp_custom_models as registry
from buzz.transcriber.transcriber import TranscriptionOptions
from buzz.widgets.preferences_dialog import models_preferences_widget
from buzz.widgets.preferences_dialog.models_preferences_widget import (
    ModelsPreferencesWidget,
)
from buzz.widgets.transcriber import transcription_options_group_box
from buzz.widgets.transcriber.transcription_options_group_box import (
    TranscriptionOptionsGroupBox,
)


@pytest.fixture()
def model_root(tmp_path, monkeypatch):
    """An empty model folder and registry, so no model of the user is touched."""
    root = tmp_path / "models"
    root.mkdir()
    for module in (
        model_loader,
        models_preferences_widget,
        transcription_options_group_box,
    ):
        monkeypatch.setattr(module, "model_root_dir", str(root))

    stored = []
    monkeypatch.setattr(registry, "_load_stored", lambda: list(stored))

    def save(models):
        stored[:] = models

    monkeypatch.setattr(registry, "_save_stored", save)
    return str(root)


@pytest.fixture()
def add_model(model_root, tmp_path):
    def add(name):
        path = tmp_path / f"{name}.bin"
        path.write_bytes(b"ggml")
        return registry.add_custom_model(name=name, path=str(path))

    return add


@pytest.fixture()
def warnings(monkeypatch):
    shown = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *args: shown.append(args[2]))
    return shown


def _names(model_root):
    return [model.name for model in registry.get_custom_models(model_root)]


def _preferences(qtbot, selected=None):
    widget = ModelsPreferencesWidget()
    qtbot.add_widget(widget)
    widget.model.model_type = ModelType.WHISPER_CPP
    if selected is not None:
        widget.model.whisper_model_size = WhisperModelSize.CUSTOM
        widget.model.custom_model_id = selected.id
    widget.reset()
    return widget


def _selector(qtbot, selected):
    options = TranscriptionOptions(
        model=TranscriptionModel(
            model_type=ModelType.WHISPER_CPP,
            whisper_model_size=WhisperModelSize.CUSTOM,
            custom_model_id=selected.id,
        )
    )
    widget = TranscriptionOptionsGroupBox(default_transcription_options=options)
    qtbot.add_widget(widget)
    return widget


class TestModelSelector:
    def test_keeps_selected_model(self, qtbot, add_model):
        add_model("First")
        second = add_model("Second")

        widget = _selector(qtbot, second)
        combo = widget.whisper_model_size_combo_box
        model = widget.transcription_options.model

        assert combo.currentText() == "Second"
        assert model.custom_model_id == second.id

    def test_missing_model_switches_to_other_custom_model(self, qtbot, add_model):
        missing = add_model("Missing")
        other = add_model("Other")
        os.remove(missing.path)

        widget = _selector(qtbot, missing)
        combo = widget.whisper_model_size_combo_box
        model = widget.transcription_options.model

        assert combo.findText("Missing") == -1
        assert combo.currentText() == "Other"
        assert model.custom_model_id == other.id
        assert model.get_local_model_path() == other.path

    @pytest.mark.parametrize(
        "downloaded, expected",
        [
            (WhisperModelSize.SMALL, WhisperModelSize.SMALL),
            (None, WhisperModelSize.TINY),
        ],
    )
    def test_missing_only_custom_model_switches_to_regular_model(
        self, qtbot, add_model, monkeypatch, downloaded, expected
    ):
        missing = add_model("Missing")
        os.remove(missing.path)
        monkeypatch.setattr(
            TranscriptionModel,
            "get_local_model_path",
            lambda self: "/model.bin"
            if downloaded is not None and self.whisper_model_size == downloaded
            else None,
        )

        widget = _selector(qtbot, missing)
        combo = widget.whisper_model_size_combo_box
        model = widget.transcription_options.model

        assert combo.currentData() == (expected, None)
        assert model.whisper_model_size == expected
        assert model.custom_model_id is None


class TestPreferences:
    def test_rename(self, qtbot, model_root, add_model, monkeypatch, warnings):
        first = add_model("First")
        add_model("Second")
        widget = _preferences(qtbot, first)
        assert not widget.rename_button.isHidden()
        monkeypatch.setattr(QInputDialog, "getText", lambda *args: (" Renamed ", True))

        widget.rename_button.click()

        assert _names(model_root) == ["Renamed", "Second"]
        assert warnings == []

    @pytest.mark.parametrize(
        "answer, warned",
        [(("second", True), True), (("", True), False), (("Other", False), False)],
    )
    def test_rename_rejected(
        self, qtbot, model_root, add_model, monkeypatch, warnings, answer, warned
    ):
        first = add_model("First")
        add_model("Second")
        widget = _preferences(qtbot, first)
        monkeypatch.setattr(QInputDialog, "getText", lambda *args: answer)

        widget.rename_button.click()

        assert _names(model_root) == ["First", "Second"]
        assert bool(warnings) == warned

    def test_rename_hidden_for_regular_model(self, qtbot, model_root):
        assert _preferences(qtbot).rename_button.isHidden()

    def test_add_rejects_duplicates(
        self, qtbot, model_root, add_model, monkeypatch, warnings
    ):
        first = add_model("First")
        widget = _preferences(qtbot)
        monkeypatch.setattr(
            QFileDialog, "getOpenFileName", lambda *args: (first.path, "")
        )

        widget.custom_model_name_input.setText("FIRST")
        widget.custom_model_link_input.setText("https://example.com/model.bin")
        widget.browse_local_model_button.click()
        widget.add_custom_model_button.click()
        widget.custom_model_name_input.setText("New name, same file")
        widget.browse_local_model_button.click()

        assert _names(model_root) == ["First"]
        assert len(warnings) == 3

    def test_delete_model_with_missing_file(
        self, qtbot, model_root, add_model, monkeypatch
    ):
        missing = add_model("Missing")
        add_model("Other")
        os.remove(missing.path)
        widget = _preferences(qtbot, missing)
        assert not widget.delete_button.isHidden()
        assert widget.show_file_location_button.isHidden()
        monkeypatch.setattr(
            QMessageBox, "exec", lambda self: QMessageBox.StandardButton.Yes
        )

        widget.delete_button.click()

        assert _names(model_root) == ["Other"]
