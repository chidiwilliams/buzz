from typing import Optional
import os

from PyQt6.QtCore import pyqtSignal, Qt
from PyQt6.QtWidgets import QComboBox, QWidget, QFrame
from PyQt6.QtGui import QStandardItem, QStandardItemModel

from buzz.locale import _
from buzz.transcriber.transcriber import LANGUAGES


class LanguagesComboBox(QComboBox):
    """Display the languages available for a transcription model."""

    # language is a language key from whisper.tokenizer.LANGUAGES or '' for "detect language"
    languageChanged = pyqtSignal(str)

    def __init__(
        self,
        default_language: Optional[str],
        parent: Optional[QWidget] = None,
        language_labels: Optional[dict[str, str]] = None,
    ) -> None:
        super().__init__(parent)

        favorites = os.getenv("BUZZ_FAVORITE_LANGUAGES", "").split(",")
        favorite_languages = [
            (lang, LANGUAGES[lang].title())
            for lang in favorites
            if language_labels is None and lang in LANGUAGES
        ]
        if favorite_languages:
            favorite_languages.insert(0, ("-------", "-------"))
            favorite_languages.append(("-------", "-------"))

        languages = sorted(
            [(lang, label.title()) for lang, label in (LANGUAGES if language_labels is None else language_labels).items()],
            key=lambda lang: lang[1],
        )
        self.languages = [("", _("Detect Language"))] + favorite_languages + languages

        model = QStandardItemModel()
        for lang in self.languages:
            item = QStandardItem(lang[1])
            if lang[0] == "-------":
                item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsSelectable & ~Qt.ItemFlag.ItemIsEnabled)
            model.appendRow(item)

        self.setModel(model)
        self.currentIndexChanged.connect(self.on_index_changed)

        default_language_key = default_language if default_language != "" else None
        for i, lang in enumerate(self.languages):
            if lang[0] == default_language_key:
                self.setCurrentIndex(i)

    def on_index_changed(self, index: int):
        self.languageChanged.emit(self.languages[index][0])

    def showPopup(self):
        super().showPopup()
        popup = self.findChild(QFrame)
        if popup and popup.height() > 400:
            popup.setFixedHeight(400)
