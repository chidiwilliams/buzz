from typing import Optional, List

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtWidgets import QComboBox, QWidget

from buzz.model_loader import ModelType


class ModelTypeComboBox(QComboBox):
    """Lists Buzz's model types, followed by transcription engines of plugins.

    Each item's data is a ``(ModelType, engine_key)`` tuple; ``engine_key`` is
    None for Buzz's own model types and the plugin engine key
    (``"<plugin id>/<engine id>"``) for ``ModelType.PLUGIN`` items.
    """

    changed = pyqtSignal(ModelType)

    def __init__(
        self,
        model_types: Optional[List[ModelType]] = None,
        default_model: Optional[ModelType] = None,
        parent: Optional[QWidget] = None,
        plugin_engines: Optional[list] = None,
        default_engine_key: Optional[str] = None,
    ):
        super().__init__(parent)

        if model_types is None:
            model_types = [
                model_type for model_type in ModelType if model_type.is_available()
            ]

        for model_type in model_types:
            if model_type == ModelType.PLUGIN:
                continue
            self.addItem(model_type.value, (model_type, None))

        for registered in plugin_engines or []:
            self.addItem(registered.name, (ModelType.PLUGIN, registered.key))
            if registered.engine.description:
                self.setItemData(
                    self.count() - 1,
                    registered.engine.description,
                    role=Qt.ItemDataRole.ToolTipRole,
                )

        if default_model is not None:
            self.select(default_model, default_engine_key)

        self.currentIndexChanged.connect(self.on_index_changed)

    def select(self, model_type: ModelType, engine_key: Optional[str] = None) -> bool:
        """Select an item without emitting ``changed``. Returns False if absent."""
        target = (model_type, engine_key if model_type == ModelType.PLUGIN else None)
        for index in range(self.count()):
            if self.itemData(index) == target:
                blocked = self.blockSignals(True)
                self.setCurrentIndex(index)
                self.blockSignals(blocked)
                return True
        return False

    def current_model_type(self) -> Optional[ModelType]:
        data = self.currentData()
        return data[0] if data else None

    def current_engine_key(self) -> Optional[str]:
        data = self.currentData()
        return data[1] if data else None

    def on_index_changed(self, _index: int):
        model_type = self.current_model_type()
        if model_type is not None:
            self.changed.emit(model_type)
