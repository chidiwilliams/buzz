import pytest
from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QPushButton, QMessageBox, QLineEdit, QCheckBox

from buzz.locale import _
from buzz.settings.settings import Settings
from buzz.widgets.preferences_dialog.general_preferences_widget import (
    GeneralPreferencesWidget, ValidateOpenAIApiKeyJob
)


@pytest.fixture(autouse=True)
def reset_custom_openai_base_url():
    """Restore the custom OpenAI base URL after each test.

    The widget writes to the real (non test-scoped) ``Settings``, so a test that
    sets a custom base URL would otherwise leak into the developer's Buzz config
    and into later runs, where ``ValidateOpenAIApiKeyJob`` would then query that
    URL instead of the OpenAI API.
    """
    settings = Settings()
    previous = settings.value(key=Settings.Key.CUSTOM_OPENAI_BASE_URL, default_value="")
    settings.set_value(Settings.Key.CUSTOM_OPENAI_BASE_URL, "")
    yield
    settings.set_value(Settings.Key.CUSTOM_OPENAI_BASE_URL, previous)


class TestGeneralPreferencesWidget:
    def test_prevent_sleep_while_transcribing_preference(self, qtbot):
        settings = Settings()
        previous = settings.value(
            key=Settings.Key.PREVENT_SLEEP_WHILE_TRANSCRIBING,
            default_value=True,
        )
        settings.set_value(Settings.Key.PREVENT_SLEEP_WHILE_TRANSCRIBING, False)

        try:
            widget = GeneralPreferencesWidget()
            qtbot.add_widget(widget)

            checkbox = widget.findChild(QCheckBox, "PreventSleepCheckbox")
            assert checkbox is not None
            assert not checkbox.isChecked()

            checkbox.click()

            assert checkbox.isChecked()
            assert widget.settings.value(
                key=Settings.Key.PREVENT_SLEEP_WHILE_TRANSCRIBING,
                default_value=False,
            )
        finally:
            settings.set_value(
                Settings.Key.PREVENT_SLEEP_WHILE_TRANSCRIBING,
                previous,
            )

    def test_should_disable_test_button_if_no_api_key(self, qtbot, mocker):
        mocker.patch(
            "buzz.widgets.preferences_dialog.general_preferences_widget.get_password",
            return_value="",
        )

        widget = GeneralPreferencesWidget()
        qtbot.add_widget(widget)

        test_button = widget.findChild(QPushButton)
        assert isinstance(test_button, QPushButton)

        assert test_button.text() == _("Test")
        assert not test_button.isEnabled()

        line_edit = widget.findChild(QLineEdit)
        assert isinstance(line_edit, QLineEdit)
        line_edit.setText("123")

        assert test_button.isEnabled()

    def test_should_test_openai_api_key(self, qtbot, mocker):
        mocker.patch(
            "buzz.widgets.preferences_dialog.general_preferences_widget.get_password",
            return_value="wrong-api-key",
        )

        # Never hit the real OpenAI API: a live request makes the assertion below
        # depend on network latency and on OpenAI's exact error wording, which
        # times out the 5s waitUntil on slow CI runners.
        from openai import AuthenticationError

        error_message = (
            "Incorrect API key provided: wrong-ap*-key. You can find your "
            "API key at https://platform.openai.com/account/api-keys."
        )
        mock_client = mocker.Mock()
        mock_client.models.list.side_effect = AuthenticationError(
            message=error_message,
            response=mocker.Mock(),
            body={"message": error_message},
        )
        mocker.patch(
            "buzz.widgets.preferences_dialog.general_preferences_widget.OpenAI",
            return_value=mock_client,
        )

        widget = GeneralPreferencesWidget()
        qtbot.add_widget(widget)

        test_button = widget.findChild(QPushButton)
        assert isinstance(test_button, QPushButton)

        # Patch before clicking so the mock is in place by the time the worker
        # thread's failed signal is delivered, and so it is undone afterwards.
        message_box_warning_mock = mocker.patch.object(QMessageBox, "warning")

        test_button.click()

        def mock_called():
            message_box_warning_mock.assert_called()
            assert message_box_warning_mock.call_args[0][1] == _("OpenAI API Key Test")
            assert message_box_warning_mock.call_args[0][2] == error_message

        qtbot.waitUntil(mock_called)

    def test_recording_export_preferences(self, qtbot, mocker):
        mocker.patch(
            "PyQt6.QtWidgets.QFileDialog.getExistingDirectory",
            return_value="/path/to/export/folder",
        )
        # Other tests can leave export enabled, which would leave the browse
        # button disabled after toggling the checkbox below
        Settings().set_value(Settings.Key.RECORDING_TRANSCRIBER_EXPORT_ENABLED, False)

        widget = GeneralPreferencesWidget()
        qtbot.add_widget(widget)

        browse_button = widget.findChild(QPushButton, "RecordingExportFolderBrowseButton")
        checkbox = widget.findChild(QCheckBox, "EnableRecordingExportCheckbox")

        browse_button_enabled = browse_button.isEnabled()

        qtbot.mouseClick(widget.export_enabled_checkbox, Qt.MouseButton.LeftButton)
        checkbox.setChecked(not browse_button_enabled)

        assert browse_button.isEnabled() != browse_button_enabled

        qtbot.mouseClick(widget.recording_export_folder_browse_button, Qt.MouseButton.LeftButton)

        assert widget.recording_export_folder_line_edit.text() == "/path/to/export/folder"

        assert widget.settings.value(
            key=widget.settings.Key.RECORDING_TRANSCRIBER_EXPORT_ENABLED,
            default_value=False) != browse_button_enabled
        assert widget.settings.value(
            key=widget.settings.Key.RECORDING_TRANSCRIBER_EXPORT_FOLDER,
            default_value='/home/user/documents') == '/path/to/export/folder'

    def test_cancel_export_folder_keeps_saved_folder(self, qtbot, mocker, tmp_path):
        # Canceling the folder dialog returns an empty string
        mocker.patch(
            "PyQt6.QtWidgets.QFileDialog.getExistingDirectory",
            return_value="",
        )
        settings = Settings()
        keys = {
            Settings.Key.RECORDING_TRANSCRIBER_EXPORT_ENABLED: True,
            Settings.Key.RECORDING_TRANSCRIBER_EXPORT_FOLDER: str(tmp_path),
        }
        previous = {key: settings.settings.value(key.value) for key in keys}
        for key, value in keys.items():
            settings.set_value(key, value)

        try:
            widget = GeneralPreferencesWidget()
            qtbot.add_widget(widget)

            widget.recording_export_folder_browse_button.click()

            assert widget.recording_export_folder_line_edit.text() == str(tmp_path)
            assert settings.value(
                Settings.Key.RECORDING_TRANSCRIBER_EXPORT_FOLDER, ""
            ) == str(tmp_path)
        finally:
            for key, value in previous.items():
                if value is None:
                    settings.settings.remove(key.value)
                else:
                    settings.set_value(key, value)

    def test_openai_base_url_preferences(self, qtbot, mocker):
        widget = GeneralPreferencesWidget()
        qtbot.add_widget(widget)

        settings = Settings()

        openai_base_url = settings.value(
            key=Settings.Key.CUSTOM_OPENAI_BASE_URL, default_value=""
        )

        assert openai_base_url == ""
        assert widget.custom_openai_base_url_line_edit.text() == ""

        widget.custom_openai_base_url_line_edit.setText("http://localhost:11434/v1")

        updated_openai_base_url = settings.value(
            key=Settings.Key.CUSTOM_OPENAI_BASE_URL, default_value=""
        )

        assert updated_openai_base_url == "http://localhost:11434/v1"


class TestTestOpenAIApiKeyJob:
    # No error = success
    def test_run_success(self, mocker):
        mock_client = mocker.Mock()
        mock_client.models.list.return_value = None
        mocker.patch('buzz.widgets.preferences_dialog.general_preferences_widget.OpenAI', return_value=mock_client)
        mocker.patch('buzz.settings.settings.Settings.value', return_value="") # No custom base URL

        job = ValidateOpenAIApiKeyJob(api_key="test_key")
        mock_success = mocker.Mock()
        mock_failed = mocker.Mock()
        job.signals.success.connect(mock_success)
        job.signals.failed.connect(mock_failed)

        job.run()

        mock_success.assert_called_once()
        mock_failed.assert_not_called()
        mock_client.models.list.assert_called_once()

    # Has error = failure
    def test_run_authentication_error(self, mocker):
        from openai import AuthenticationError
        mock_client = mocker.Mock()
        mock_client.models.list.side_effect = AuthenticationError(
            message="Incorrect API key provided", response=mocker.Mock(), body={"message": "Incorrect API key provided"}
        )
        mocker.patch('buzz.widgets.preferences_dialog.general_preferences_widget.OpenAI', return_value=mock_client)
        mocker.patch('buzz.settings.settings.Settings.value', return_value="") # No custom base URL

        job = ValidateOpenAIApiKeyJob(api_key="wrong_key")
        mock_success = mocker.Mock()
        mock_failed = mocker.Mock()
        job.signals.success.connect(mock_success)
        job.signals.failed.connect(mock_failed)

        job.run()

        mock_success.assert_not_called()
        mock_failed.assert_called_once_with("Incorrect API key provided")
        mock_client.models.list.assert_called_once()


def test_openai_api_model_placeholder_follows_base_url(qtbot):
    widget = GeneralPreferencesWidget()
    qtbot.add_widget(widget)
    model = widget.openai_api_model_line_edit

    assert model.text() == ""
    assert model.placeholderText() == "gpt-transcribe"

    widget.custom_openai_base_url_line_edit.setText("https://example.test/v1")
    assert model.placeholderText() == "whisper-1"

    widget.custom_openai_base_url_line_edit.setText("https://api.openai.com/v1")
    assert model.placeholderText() == "gpt-transcribe"
