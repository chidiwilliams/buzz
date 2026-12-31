import os
from unittest.mock import patch

import pytest
from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QComboBox, QPushButton
from pytestqt.qtbot import QtBot

from buzz.locale import _
from buzz.model_loader import (
    TranscriptionModel,
    ModelType,
    WhisperModelSize,
)
from buzz.widgets.preferences_dialog.models_preferences_widget import (
    ModelsPreferencesWidget,
)
from tests.model_loader import get_model_path


class TestModelsPreferencesWidget:
    @pytest.fixture(scope="class")
    def clear_model_cache(self):
        for model_type in ModelType:
            if model_type.is_available():
                path = TranscriptionModel(model_type=model_type).get_local_model_path()
                if path and os.path.isfile(path):
                    os.remove(path)

    @staticmethod
    def get_child_names(group_item) -> list[str]:
        return [group_item.child(i).text(0) for i in range(group_item.childCount())]

    @classmethod
    def get_child_named(cls, group_item, name: str):
        for i in range(group_item.childCount()):
            child = group_item.child(i)
            if child.text(0) == name:
                return child
        return None

    def test_should_show_model_list(self, qtbot):
        widget = ModelsPreferencesWidget()
        qtbot.add_widget(widget)

        first_item = widget.model_list_widget.topLevelItem(0)
        assert first_item.text(0) == _("Downloaded")

        second_item = widget.model_list_widget.topLevelItem(1)
        assert second_item.text(0) == _("Available for Download")

    def test_should_change_model_type(self, qtbot):
        widget = ModelsPreferencesWidget()
        qtbot.add_widget(widget)

        combo_box = widget.findChild(QComboBox)
        assert isinstance(combo_box, QComboBox)
        combo_box.setCurrentText("Faster Whisper")

        first_item = widget.model_list_widget.topLevelItem(0)
        assert first_item.text(0) == _("Downloaded")

        second_item = widget.model_list_widget.topLevelItem(1)
        assert second_item.text(0) == _("Available for Download")

    def test_should_download_model(self, qtbot: QtBot, clear_model_cache):
        # make progress dialog non-modal to unblock qtbot.wait_until
        widget = ModelsPreferencesWidget(
            progress_dialog_modality=Qt.WindowModality.NonModal
        )
        qtbot.add_widget(widget)

        assert widget.model.get_local_model_path() is None

        available_item = widget.model_list_widget.topLevelItem(1)
        assert available_item.text(0) == _("Available for Download")

        # Other model sizes may already be cached on the machine running the
        # tests, so look Tiny up by name instead of assuming a list position.
        tiny_item = self.get_child_named(available_item, "Tiny")
        assert tiny_item is not None
        tiny_item.setSelected(True)

        download_button = widget.findChild(QPushButton, "DownloadButton")
        assert isinstance(download_button, QPushButton)

        assert download_button.text() == _("Download")
        download_button.click()

        def downloaded_model():
            assert not download_button.isVisible()

            _downloaded_item = widget.model_list_widget.topLevelItem(0)
            assert "Tiny" in self.get_child_names(_downloaded_item)

            _available_item = widget.model_list_widget.topLevelItem(1)
            assert "Tiny" not in self.get_child_names(_available_item)

            assert os.path.isfile(widget.model.get_local_model_path())

        qtbot.wait_until(callback=downloaded_model, timeout=60_000)

    @pytest.fixture(scope="class")
    def default_model_path(self) -> str:
        return get_model_path(transcription_model=(TranscriptionModel.default()))

    def test_should_show_downloaded_model(self, qtbot, default_model_path):
        widget = ModelsPreferencesWidget()
        widget.show()
        qtbot.add_widget(widget)

        downloaded_item = widget.model_list_widget.topLevelItem(0)
        assert downloaded_item.text(0) == _("Downloaded")

        tiny_item = self.get_child_named(downloaded_item, "Tiny")
        assert tiny_item is not None
        tiny_item.setSelected(True)

        delete_button = widget.findChild(QPushButton, "DeleteButton")
        assert delete_button.isVisible()

        show_file_location_button = widget.findChild(
            QPushButton, "ShowFileLocationButton"
        )
        assert show_file_location_button.isVisible()

    def test_should_offer_download_only_for_missing_custom_model(self, qtbot):
        widget = ModelsPreferencesWidget()
        qtbot.add_widget(widget)
        widget.model.model_type = ModelType.FASTER_WHISPER
        widget.model.whisper_model_size = WhisperModelSize.CUSTOM

        def local_path(model):
            if model.hugging_face_model_id == "org/downloaded":
                return "/models/org-downloaded"
            return None

        def buttons_shown():
            return (
                not widget.download_button.isHidden(),
                not widget.delete_button.isHidden(),
                not widget.show_file_location_button.isHidden(),
            )

        with patch.object(
            TranscriptionModel, "get_local_model_path", autospec=True, side_effect=local_path
        ):
            widget.custom_model_id_input.setText("org/downloaded")
            assert buttons_shown() == (False, True, True)

            # The saved ID is loaded when the widget is refreshed
            widget.reset()
            assert buttons_shown() == (False, True, True)

            widget.custom_model_id_input.setText("org/missing")
            assert buttons_shown() == (True, False, False)
            assert widget.download_button.isEnabled()

            widget.custom_model_id_input.setText("")
            assert buttons_shown() == (True, False, False)
            assert not widget.download_button.isEnabled()
