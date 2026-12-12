from typing import Optional

from PyQt6.QtWidgets import (
    QDialog,
    QWidget,
    QVBoxLayout,
    QFormLayout,
    QDialogButtonBox,
    QLabel,
)

from buzz.locale import _
from buzz.plugins.base import _coerce_bool  # noqa: F401 - re-exported
from buzz.widgets.plugins_dialog.config_field_editor import (
    config_editor_value,
    create_config_editor,
)


class PluginSettingsDialog(QDialog):
    """Settings editor for a single plugin, generated from its config schema."""

    def __init__(
        self,
        plugin_manager,
        plugin_id: str,
        parent: Optional[QWidget] = None,
    ):
        super().__init__(parent)

        self.plugin_manager = plugin_manager
        self.plugin_id = plugin_id
        self.plugin = plugin_manager.plugins.get(plugin_id)
        self._editors = {}

        self.setMinimumWidth(500)

        layout = QVBoxLayout(self)

        if self.plugin is None:
            layout.addWidget(QLabel(_("Plugin not available.")))
            return

        self.setWindowTitle(self.plugin.metadata.name)

        if self.plugin.metadata.description:
            description = QLabel(self.plugin.metadata.description)
            description.setWordWrap(True)
            layout.addWidget(description)

        form = QFormLayout()
        values = plugin_manager.get_config(plugin_id)

        for field in self.plugin.metadata.config_fields:
            value = values.get(field.key, field.default)
            editor = self._create_editor(field, value)
            self._editors[field.key] = (field, editor)
            label = QLabel(field.label or field.key)
            # Show the field's description as a tooltip on both the label and
            # the input, since it is the only place the description surfaces.
            if field.description:
                label.setToolTip(field.description)
                editor.setToolTip(field.description)
            form.addRow(label, editor)

        layout.addLayout(form)

        button_box = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok
            | QDialogButtonBox.StandardButton.Cancel,
            self,
        )
        button_box.button(QDialogButtonBox.StandardButton.Ok).setText(_("Ok"))
        button_box.button(QDialogButtonBox.StandardButton.Cancel).setText(_("Cancel"))
        button_box.accepted.connect(self.on_accept)
        button_box.rejected.connect(self.reject)
        layout.addWidget(button_box)

    def _create_editor(self, field, value):
        return create_config_editor(field, value, self)

    def _editor_value(self, field, editor):
        return config_editor_value(field, editor)

    def on_accept(self):
        values = {
            key: self._editor_value(field, editor)
            for key, (field, editor) in self._editors.items()
        }
        self.plugin_manager.set_config(self.plugin_id, values)
        self.accept()

