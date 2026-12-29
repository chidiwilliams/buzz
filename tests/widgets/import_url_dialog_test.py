from unittest.mock import patch
import pytest

from buzz.locale import _
from buzz.widgets.import_url_dialog import ImportURLDialog


class TestImportURLDialog:
    @pytest.mark.parametrize(
        "url",
        ["", "bad-url", "example.com/audio.mp3", "https://", "ftp://example.com/a.mp3"],
    )
    def test_should_show_error_with_invalid_url(self, qtbot, url):
        dialog = ImportURLDialog()
        dialog.line_edit.setText(url)

        with patch("PyQt6.QtWidgets.QMessageBox.critical") as mock_critical:
            dialog.button_box.button(dialog.button_box.StandardButton.Ok).click()
            mock_critical.assert_called_with(
                dialog, _("Invalid URL"), _("The URL you entered is invalid.")
            )

    @pytest.mark.parametrize(
        "url",
        [
            "https://example.com",
            "https://www.youtube.com/watch?v=AuZoDsNmG_s&t=3s",
            "https://upload.wikimedia.org/wikipedia/commons/5/5d/Interview_(2020).ogg",
            "https://example.com/audio,part=1;v=2.mp3",
            "https://example.com/año-nuevo.mp3",
            "https://www.españa.example/audio.mp3",
            "https://podcast.technology/episode1.mp3",
            "HTTPS://Example.com/audio.mp3",
            "http://localhost:8080/audio.mp3",
            "http://192.168.1.10/audio.mp3",
            "http://[::1]:8080/audio.mp3",
        ],
    )
    def test_should_return_url_with_valid_url(self, qtbot, url):
        dialog = ImportURLDialog()
        dialog.line_edit.setText(url)

        dialog.button_box.button(dialog.button_box.StandardButton.Ok).click()
        assert dialog.url == url

    def test_should_remove_spaces_around_url(self, qtbot):
        dialog = ImportURLDialog()
        dialog.line_edit.setText(" https://example.com/audio.mp3 ")

        dialog.button_box.button(dialog.button_box.StandardButton.Ok).click()
        assert dialog.url == "https://example.com/audio.mp3"
