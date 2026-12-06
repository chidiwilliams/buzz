"""Input widgets for plugin ConfigFields, shared by the plugin settings dialog
and the transcription engine options in the transcription dialogs."""

from typing import Any, Callable, Optional

from PyQt6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QPlainTextEdit,
    QSpinBox,
    QWidget,
)

from buzz.plugins.base import ConfigField, ConfigFieldType
from buzz.widgets.line_edit import LineEdit
from buzz.widgets.password_line_edit import PasswordLineEdit

_INT_LIMIT = 2_147_483_647


def create_config_editor(
    field: ConfigField, value: Any, parent: Optional[QWidget] = None
) -> QWidget:
    value = field.coerce(value)

    if field.type == ConfigFieldType.BOOL:
        checkbox = QCheckBox(parent)
        checkbox.setChecked(bool(value))
        return checkbox

    if field.type == ConfigFieldType.TEXTAREA:
        editor = QPlainTextEdit(parent)
        editor.setPlainText(str(value) if value is not None else "")
        editor.setMinimumHeight(100)
        if field.placeholder:
            editor.setPlaceholderText(field.placeholder)
        return editor

    if field.type == ConfigFieldType.PASSWORD:
        return PasswordLineEdit(
            str(value) if value is not None else "", field.placeholder, parent
        )

    if field.type == ConfigFieldType.CHOICE:
        combo = QComboBox(parent)
        for choice_value, choice_label in field.choices:
            combo.addItem(choice_label, choice_value)
        index = combo.findData(value)
        combo.setCurrentIndex(index if index >= 0 else 0)
        return combo

    if field.type == ConfigFieldType.INTEGER:
        spin = QSpinBox(parent)
        spin.setRange(
            int(field.minimum) if field.minimum is not None else -_INT_LIMIT,
            int(field.maximum) if field.maximum is not None else _INT_LIMIT,
        )
        spin.setSingleStep(int(field.step) if field.step else 1)
        spin.setValue(int(value) if value not in (None, "") else 0)
        return spin

    if field.type == ConfigFieldType.FLOAT:
        spin = QDoubleSpinBox(parent)
        spin.setDecimals(field.decimals)
        spin.setRange(
            field.minimum if field.minimum is not None else -1e12,
            field.maximum if field.maximum is not None else 1e12,
        )
        spin.setSingleStep(field.step if field.step else 10 ** -field.decimals)
        spin.setValue(float(value) if value not in (None, "") else 0.0)
        return spin

    editor = LineEdit(str(value) if value is not None else "", parent)
    if field.placeholder:
        editor.setPlaceholderText(field.placeholder)
    return editor


def config_editor_value(field: ConfigField, editor: QWidget) -> Any:
    if field.type == ConfigFieldType.BOOL:
        return editor.isChecked()
    if field.type == ConfigFieldType.TEXTAREA:
        return editor.toPlainText()
    if field.type == ConfigFieldType.CHOICE:
        return editor.currentData()
    if field.type in (ConfigFieldType.INTEGER, ConfigFieldType.FLOAT):
        return editor.value()
    return editor.text()


def connect_config_editor(
    field: ConfigField, editor: QWidget, callback: Callable[[], None]
) -> None:
    """Call ``callback`` whenever the user changes the editor's value."""
    if field.type == ConfigFieldType.BOOL:
        editor.stateChanged.connect(lambda _state: callback())
    elif field.type == ConfigFieldType.TEXTAREA:
        editor.textChanged.connect(callback)
    elif field.type == ConfigFieldType.CHOICE:
        editor.currentIndexChanged.connect(lambda _index: callback())
    elif field.type in (ConfigFieldType.INTEGER, ConfigFieldType.FLOAT):
        editor.valueChanged.connect(lambda _value: callback())
    else:
        editor.textChanged.connect(lambda _text: callback())
