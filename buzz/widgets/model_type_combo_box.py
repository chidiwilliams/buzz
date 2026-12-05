from typing import Optional, List

from PyQt6.QtCore import pyqtSignal
from PyQt6.QtWidgets import QComboBox, QWidget

from buzz.model_loader import ModelType


class ModelTypeComboBox(QComboBox):
    changed = pyqtSignal(ModelType)

    def __init__(
        self,
        model_types: Optional[List[ModelType]] = None,
        default_model: Optional[ModelType] = None,
        parent: Optional[QWidget] = None,
    ):
        super().__init__(parent)

        if model_types is None:
            model_types = [
                model_type for model_type in ModelType if model_type.is_available()
            ]

        for model_type in model_types:
            self.addItem(model_type.display_name, model_type.value)

        self.currentIndexChanged.connect(self.on_index_changed)
        if default_model is not None:
            index = self.findData(default_model.value)
            if index >= 0:
                self.setCurrentIndex(index)

    def on_index_changed(self, index: int):
        if index >= 0:
            self.changed.emit(ModelType(self.itemData(index)))
