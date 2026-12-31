import platform
from typing import Optional, List

from PyQt6.QtCore import pyqtSignal, QLocale, Qt
from PyQt6.QtGui import QIcon
from PyQt6.QtWidgets import QGroupBox, QWidget, QFormLayout, QComboBox, QLabel, QHBoxLayout

from buzz.locale import _
from buzz.settings.settings import Settings
from buzz.widgets.icon import INFO_ICON_PATH
from buzz.model_loader import (
    ModelType,
    TranscriptionModel,
    WhisperModelSize,
    model_root_dir,
    is_mms_model,
)
from buzz.plugins import engines
from buzz.settings.whisper_cpp_custom_models import get_custom_models
from buzz.transcriber.transcriber import TranscriptionOptions, Task
from buzz.widgets.model_type_combo_box import ModelTypeComboBox
from buzz.widgets.openai_api_key_line_edit import OpenAIAPIKeyLineEdit
from buzz.widgets.plugins_dialog.config_field_editor import (
    config_editor_value,
    connect_config_editor,
    create_config_editor,
)
from buzz.widgets.transcriber.advanced_settings_button import AdvancedSettingsButton
from buzz.widgets.transcriber.advanced_settings_dialog import AdvancedSettingsDialog
from buzz.widgets.transcriber.hugging_face_search_line_edit import (
    HuggingFaceSearchLineEdit,
)
from buzz.widgets.transcriber.languages_combo_box import LanguagesComboBox
from buzz.widgets.transcriber.mms_language_line_edit import MMSLanguageLineEdit
from buzz.widgets.transcriber.tasks_combo_box import TasksComboBox


# Keys stored next to an engine's option values to remember the model and
# language last chosen for it. Never valid option keys (see resolve_options).
_SAVED_MODEL_KEY = "__model_id__"
_SAVED_LANGUAGE_KEY = "__language__"


class TranscriptionOptionsGroupBox(QGroupBox):
    transcription_options: TranscriptionOptions
    transcription_options_changed = pyqtSignal(TranscriptionOptions)

    def __init__(
        self,
        default_transcription_options: TranscriptionOptions = TranscriptionOptions(),
        model_types: Optional[List[ModelType]] = None,
        parent: Optional[QWidget] = None,
        show_recording_settings: bool = False,
    ):
        super().__init__(title="", parent=parent)
        self.settings = Settings()
        self.ui_locale = self.settings.value(Settings.Key.UI_LOCALE, QLocale().name())
        self.transcription_options = default_transcription_options

        self.form_layout = QFormLayout(self)

        # Transcription engines of enabled plugins, for live recording when the
        # recording settings are shown, else for file transcription.
        self.plugin_engines = engines.list_engines(live=show_recording_settings)
        self._plugin_option_editors = {}
        self._ensure_valid_model(model_types)

        self.model_type_combo_box = ModelTypeComboBox(
            model_types=model_types,
            default_model=default_transcription_options.model.model_type,
            parent=self,
            plugin_engines=self.plugin_engines,
            default_engine_key=default_transcription_options.model.plugin_engine_id,
        )
        self.model_type_combo_box.changed.connect(self.on_model_type_changed)

        self.advanced_settings_dialog = AdvancedSettingsDialog(
            transcription_options=self.transcription_options,
            parent=self,
            show_recording_settings=show_recording_settings,
        )
        self.advanced_settings_dialog.transcription_options_changed.connect(
            self.on_transcription_options_changed
        )

        self.whisper_model_size_combo_box = QComboBox(self)
        # Items are populated in reset_visible_rows so that Whisper.cpp custom
        # models can be listed by name. Each item stores a
        # (WhisperModelSize, custom_model_id) tuple as its data.
        self.whisper_model_size_combo_box.currentIndexChanged.connect(
            self.on_whisper_model_size_changed
        )

        self.openai_access_token_edit = OpenAIAPIKeyLineEdit(
            key=default_transcription_options.openai_access_token, parent=self
        )
        self.openai_access_token_edit.key_changed.connect(
            self.on_openai_access_token_edit_changed
        )

        self.hugging_face_search_line_edit = HuggingFaceSearchLineEdit(
            default_value=default_transcription_options.model.hugging_face_model_id
        )
        self.hugging_face_search_line_edit.model_selected.connect(
            self.on_hugging_face_model_changed
        )
        self.hugging_face_search_line_edit.setVisible(False)

        self.tasks_combo_box = TasksComboBox(
            default_task=self.transcription_options.task, parent=self
        )
        self.tasks_combo_box.taskChanged.connect(self.on_task_changed)

        self.languages_combo_box = LanguagesComboBox(
            default_language=self.transcription_options.language, parent=self
        )
        self.languages_combo_box.languageChanged.connect(self.on_language_changed)

        # MMS language input (text field for ISO 639-3 codes)
        self.mms_language_line_edit = MMSLanguageLineEdit(
            default_language="eng", parent=self
        )
        self.mms_language_line_edit.languageChanged.connect(self.on_mms_language_changed)
        self.mms_language_line_edit.setVisible(False)

        # Rows of plugin transcription engines
        self.plugin_model_combo_box = QComboBox(self)
        self.plugin_model_combo_box.currentIndexChanged.connect(
            self.on_plugin_model_changed
        )
        self.plugin_language_combo_box = QComboBox(self)
        self.plugin_language_combo_box.currentIndexChanged.connect(
            self.on_plugin_language_changed
        )
        self.plugin_options_widget = QWidget(self)
        self.plugin_options_layout = QFormLayout(self.plugin_options_widget)
        self.plugin_options_layout.setContentsMargins(0, 0, 0, 0)

        self.advanced_settings_button = AdvancedSettingsButton(self)
        self.advanced_settings_button.clicked.connect(self.open_advanced_settings)

        self.form_layout.addRow(_("Model:"), self.model_type_combo_box)

        if platform.system() == "Darwin" and platform.machine() == "arm64":
            self.whisper_model_size_layout = QHBoxLayout()
            self.whisper_model_size_layout.setContentsMargins(0, 0, 0, 0)
            self.whisper_model_size_layout.setSpacing(0)

            self.whisper_model_size_layout.addWidget(self.whisper_model_size_combo_box)

            self.load_note_tooltip_icon = QLabel()
            self.load_note_tooltip_icon.setPixmap(QIcon(INFO_ICON_PATH).pixmap(23, 23))
            self.load_note_tooltip_icon.setToolTip(
                _("First time use of a model may take up to several minutest to load."))
            self.whisper_model_size_layout.addWidget(self.load_note_tooltip_icon)

            self.form_layout.addRow("", self.whisper_model_size_layout)
        else:
            self.load_note_tooltip_icon = None
            self.whisper_model_size_layout = None
            self.form_layout.addRow("", self.whisper_model_size_combo_box)

        self.form_layout.addRow("", self.hugging_face_search_line_edit)
        self.form_layout.addRow("", self.plugin_model_combo_box)
        self.form_layout.addRow(_("Api Key:"), self.openai_access_token_edit)
        self.form_layout.addRow(_("Task:"), self.tasks_combo_box)
        self.form_layout.addRow(_("Language:"), self.languages_combo_box)
        self.form_layout.addRow(_("Language:"), self.mms_language_line_edit)
        self.form_layout.addRow(_("Language:"), self.plugin_language_combo_box)
        self.form_layout.addRow(self.plugin_options_widget)

        self.reset_visible_rows()

        self.form_layout.addRow("", self.advanced_settings_button)

        self.setLayout(self.form_layout)

    def on_openai_access_token_edit_changed(self, access_token: str):
        self.transcription_options.openai_access_token = access_token
        self.transcription_options_changed.emit(self.transcription_options)

    def on_language_changed(self, language: str):
        if language == "":
            language = None

        self.transcription_options.language = language
        self.transcription_options_changed.emit(self.transcription_options)

    def on_mms_language_changed(self, language: str):
        """Handle MMS language code changes."""
        if language == "":
            language = "eng"  # Default to English for MMS

        self.transcription_options.language = language
        self.transcription_options_changed.emit(self.transcription_options)

    def on_task_changed(self, task: Task):
        self.transcription_options.task = task
        self.transcription_options_changed.emit(self.transcription_options)

    def open_advanced_settings(self):
        self.advanced_settings_dialog.exec()

    def on_transcription_options_changed(
        self, transcription_options: TranscriptionOptions
    ):
        self.transcription_options = transcription_options
        self.transcription_options_changed.emit(transcription_options)

    def reset_visible_rows(self):
        model_type = self.transcription_options.model.model_type
        whisper_model_size = self.transcription_options.model.whisper_model_size

        self.hugging_face_search_line_edit.search_native_asr = model_type == ModelType.HUGGING_FACE
        if (model_type == ModelType.HUGGING_FACE
            or (whisper_model_size == WhisperModelSize.CUSTOM
                and model_type == ModelType.FASTER_WHISPER)):
            self.transcription_options.model.hugging_face_model_id = (
                self.settings.load_custom_model_id(self.transcription_options.model))
            self.hugging_face_search_line_edit.setText(
                self.transcription_options.model.hugging_face_model_id)

        self.form_layout.setRowVisible(
            self.hugging_face_search_line_edit,
            (model_type == ModelType.HUGGING_FACE)
            or (model_type == ModelType.FASTER_WHISPER
                and whisper_model_size == WhisperModelSize.CUSTOM),
            )

        self._populate_whisper_model_size_combo_box()
        self._populate_plugin_rows()

        self.form_layout.setRowVisible(
            self.whisper_model_size_combo_box,
            (model_type == ModelType.WHISPER)
            or (model_type == ModelType.WHISPER_CPP)
            or (model_type == ModelType.FASTER_WHISPER),
        )
        if self.whisper_model_size_layout is not None:
            self.form_layout.setRowVisible(
                self.whisper_model_size_layout,
                (model_type == ModelType.WHISPER)
                or (model_type == ModelType.WHISPER_CPP)
                or (model_type == ModelType.FASTER_WHISPER),
            )

        self.form_layout.setRowVisible(
            self.openai_access_token_edit, model_type == ModelType.OPEN_AI_WHISPER_API
        )

        registered = self.transcription_options.model.plugin_engine()
        supports_task = model_type != ModelType.PLUGIN or (
            registered is not None and registered.engine.supports_translation
        )
        self.form_layout.setRowVisible(self.tasks_combo_box, supports_task)
        if not supports_task and self.transcription_options.task != Task.TRANSCRIBE:
            # The engine only transcribes; don't record a hidden "translate".
            self.transcription_options.task = Task.TRANSCRIBE
            self.tasks_combo_box.blockSignals(True)
            self.tasks_combo_box.setCurrentIndex(
                self.tasks_combo_box.tasks.index(Task.TRANSCRIBE)
            )
            self.tasks_combo_box.blockSignals(False)
        self.advanced_settings_dialog.initial_prompt_text_edit.setEnabled(
            self._supports_initial_prompt()
        )

        # Note on Apple Silicon Macs
        if self.load_note_tooltip_icon is not None:
            self.load_note_tooltip_icon.setVisible(
                self.transcription_options.model.model_type == ModelType.WHISPER_CPP
            )

        # Update language widget visibility (MMS vs Whisper)
        self._update_language_widget_visibility()

    def on_model_type_changed(self, model_type: ModelType):
        previous_model_type = self.transcription_options.model.model_type
        self.transcription_options.model.model_type = model_type
        if model_type == ModelType.PLUGIN:
            engine_key = self.model_type_combo_box.current_engine_key()
            if (
                previous_model_type != ModelType.PLUGIN
                or engine_key != self.transcription_options.model.plugin_engine_id
            ):
                self.transcription_options.model.plugin_engine_id = engine_key
                # Pick this engine's remembered model, language and options.
                self.transcription_options.model.plugin_model_id = None
                self.transcription_options.plugin_options = {}
                self._plugin_engine_changed = True
        if not self._supports_initial_prompt():
            self.transcription_options.initial_prompt = ""

        if (self.transcription_options.model.whisper_model_size == WhisperModelSize.LUMII
                and model_type != ModelType.WHISPER_CPP):
            self.transcription_options.model.whisper_model_size = WhisperModelSize.LARGEV3TURBO

        self.reset_visible_rows()
        self.transcription_options_changed.emit(self.transcription_options)

    def _populate_whisper_model_size_combo_box(self):
        """Rebuild the model-size items, listing Whisper.cpp custom models by name.

        Each item stores a (WhisperModelSize, custom_model_id) tuple. Regular
        sizes use a None id; Whisper.cpp custom models carry their registry id so
        several of them can coexist and be selected independently.
        """
        model_type = self.transcription_options.model.model_type
        combo = self.whisper_model_size_combo_box

        combo.blockSignals(True)
        combo.clear()

        for size in WhisperModelSize:
            if size in {WhisperModelSize.CUSTOM, WhisperModelSize.LUMII}:
                continue
            combo.addItem(size.value.title(), (size, None))

        # LUMII (Latvian) is only offered for Whisper.cpp in the Latvian locale.
        if model_type == ModelType.WHISPER_CPP and self.ui_locale == "lv_LV":
            combo.addItem(
                WhisperModelSize.LUMII.value.title(), (WhisperModelSize.LUMII, None)
            )

        if model_type == ModelType.FASTER_WHISPER:
            combo.addItem(
                WhisperModelSize.CUSTOM.value.title(), (WhisperModelSize.CUSTOM, None)
            )
        elif model_type == ModelType.WHISPER_CPP:
            for model in get_custom_models(model_root_dir):
                # Only offer custom models whose file is actually present, so
                # entries left behind by a deleted or failed model don't linger
                # in the transcription selector.
                probe = TranscriptionModel(
                    model_type=ModelType.WHISPER_CPP,
                    whisper_model_size=WhisperModelSize.CUSTOM,
                    custom_model_id=model.id,
                )
                if probe.get_local_model_path() is None:
                    continue
                combo.addItem(
                    model.name or _("Custom"), (WhisperModelSize.CUSTOM, model.id)
                )

        self._select_current_whisper_model_size()
        combo.blockSignals(False)

    def _select_current_whisper_model_size(self):
        combo = self.whisper_model_size_combo_box
        model = self.transcription_options.model
        target = (model.whisper_model_size, getattr(model, "custom_model_id", None))

        for index in range(combo.count()):
            if combo.itemData(index) == target:
                combo.setCurrentIndex(index)
                return
        # Fall back to matching by size alone (e.g. a custom id that no longer
        # exists), so the selection stays valid.
        for index in range(combo.count()):
            data = combo.itemData(index)
            if data is not None and data[0] == model.whisper_model_size:
                combo.setCurrentIndex(index)
                break
        else:
            if model.model_type == ModelType.WHISPER_CPP:
                combo.setCurrentIndex(self._first_downloaded_model_index())

        if model.model_type == ModelType.WHISPER_CPP and combo.currentData() is not None:
            # Use the model that is shown, not the one that is no longer available.
            model.whisper_model_size, model.custom_model_id = combo.currentData()

    def _first_downloaded_model_index(self) -> int:
        """Index of the first downloaded Whisper.cpp model, or of the first model
        in the list if none is downloaded."""
        combo = self.whisper_model_size_combo_box
        for index in range(combo.count()):
            size, custom_model_id = combo.itemData(index)
            candidate = TranscriptionModel(
                model_type=ModelType.WHISPER_CPP,
                whisper_model_size=size,
                custom_model_id=custom_model_id,
            )
            if candidate.get_local_model_path() is not None:
                return index
        return 0

    def on_whisper_model_size_changed(self, _index: int):
        data = self.whisper_model_size_combo_box.currentData()
        if data is None:
            return
        model_size, custom_model_id = data
        self.transcription_options.model.whisper_model_size = model_size
        self.transcription_options.model.custom_model_id = custom_model_id

        self.reset_visible_rows()

        self.transcription_options_changed.emit(self.transcription_options)

    def on_hugging_face_model_changed(self, model: str):
        self.transcription_options.model.hugging_face_model_id = model
        self.transcription_options_changed.emit(self.transcription_options)

        self.settings.save_custom_model_id(self.transcription_options.model)

        # Update language widget visibility based on whether this is an MMS model
        self._update_language_widget_visibility()

    def _update_language_widget_visibility(self):
        """Update language widget visibility based on whether the selected model is MMS."""
        model_type = self.transcription_options.model.model_type
        model_id = self.transcription_options.model.hugging_face_model_id

        if model_type == ModelType.PLUGIN:
            # _populate_plugin_rows shows the engine's own languages.
            self.form_layout.setRowVisible(self.mms_language_line_edit, False)
            self.form_layout.setRowVisible(self.languages_combo_box, False)
            return

        # Check if this is an MMS model
        is_mms = (model_type == ModelType.HUGGING_FACE and is_mms_model(model_id))

        # Show MMS language input for MMS models, show dropdown for others
        self.form_layout.setRowVisible(self.mms_language_line_edit, is_mms)
        self.form_layout.setRowVisible(self.languages_combo_box, not is_mms)

        # Sync the language value when switching between MMS and non-MMS
        if is_mms:
            # When switching to MMS, use the MMS language input value
            mms_lang = self.mms_language_line_edit.language()
            if mms_lang:
                self.transcription_options.language = mms_lang
                self.transcription_options_changed.emit(self.transcription_options)
        else:
            # When switching from MMS to a regular model, use the dropdown's current value
            # This prevents invalid MMS language codes (like "eng") being used with Whisper
            current_index = self.languages_combo_box.currentIndex()
            dropdown_lang = self.languages_combo_box.languages[current_index][0]
            if self.transcription_options.language != dropdown_lang:
                self.transcription_options.language = dropdown_lang if dropdown_lang else None
                self.transcription_options_changed.emit(self.transcription_options)

    # --- plugin transcription engines ---------------------------------------

    def _ensure_valid_model(self, model_types: Optional[List[ModelType]]):
        """Fall back to a built-in model if the saved plugin engine is gone."""
        model = self.transcription_options.model
        if model.model_type != ModelType.PLUGIN:
            return
        if any(e.key == model.plugin_engine_id for e in self.plugin_engines):
            return
        available = [
            model_type
            for model_type in (model_types or list(ModelType))
            if model_type.is_available()
        ]
        default = TranscriptionModel.default()
        if available and default.model_type not in available:
            default = TranscriptionModel(model_type=available[0])
        self.transcription_options.model = default
        self.transcription_options.plugin_options = {}

    def _supports_initial_prompt(self) -> bool:
        model = self.transcription_options.model
        if model.model_type == ModelType.PLUGIN:
            registered = model.plugin_engine()
            return registered is not None and registered.engine.supports_initial_prompt
        return model.model_type.supports_initial_prompt

    def _populate_plugin_rows(self):
        """Build the model, language and option rows of the selected engine."""
        model = self.transcription_options.model
        registered = (
            model.plugin_engine() if model.model_type == ModelType.PLUGIN else None
        )
        # On an engine switch, ignore the language of the previous engine and
        # use the one remembered for this engine instead.
        engine_changed = getattr(self, "_plugin_engine_changed", False)
        self._plugin_engine_changed = False

        if registered is None:
            self.form_layout.setRowVisible(self.plugin_model_combo_box, False)
            self.form_layout.setRowVisible(self.plugin_language_combo_box, False)
            self._clear_plugin_options()
            self.form_layout.setRowVisible(self.plugin_options_widget, False)
            return

        saved = engines.load_saved_options(registered.key)

        # Models
        models = registered.models()
        model_ids = [m.id for m in models]
        if model.plugin_model_id not in model_ids:
            saved_model = saved.get(_SAVED_MODEL_KEY)
            if saved_model in model_ids:
                model.plugin_model_id = saved_model
            else:
                model.plugin_model_id = model_ids[0] if model_ids else ""
        combo = self.plugin_model_combo_box
        combo.blockSignals(True)
        combo.clear()
        for engine_model in models:
            combo.addItem(engine_model.name, engine_model.id)
            if engine_model.description:
                combo.setItemData(
                    combo.count() - 1,
                    engine_model.description,
                    role=Qt.ItemDataRole.ToolTipRole,
                )
        combo.setCurrentIndex(max(0, combo.findData(model.plugin_model_id)))
        combo.blockSignals(False)
        self.form_layout.setRowVisible(combo, len(models) > 0)

        self._populate_plugin_language(registered, saved, engine_changed)
        self._populate_plugin_options(registered)

    def _populate_plugin_language(self, registered, saved: dict, engine_changed: bool):
        model_id = self.transcription_options.model.plugin_model_id or ""
        languages = registered.languages(model_id)
        combo = self.plugin_language_combo_box
        combo.blockSignals(True)
        combo.clear()
        if languages is None:
            combo.blockSignals(False)
            self.form_layout.setRowVisible(combo, False)
            self.transcription_options.language = None
            return

        if registered.engine.supports_language_detection:
            combo.addItem(_("Detect Language"), "")
        for code, label in languages:
            combo.addItem(label, code)

        codes = [combo.itemData(i) for i in range(combo.count())]
        current = self.transcription_options.language or ""
        if engine_changed or current not in codes:
            remembered = saved.get(_SAVED_LANGUAGE_KEY)
            if remembered in codes:
                current = remembered
            elif current not in codes:
                current = codes[0] if codes else ""
        combo.setCurrentIndex(max(0, combo.findData(current)))
        combo.blockSignals(False)
        self.form_layout.setRowVisible(combo, combo.count() > 0)
        self.transcription_options.language = combo.currentData() or None

    def _clear_plugin_options(self):
        while self.plugin_options_layout.rowCount() > 0:
            self.plugin_options_layout.removeRow(0)
        self._plugin_option_editors = {}

    def _populate_plugin_options(self, registered):
        self._clear_plugin_options()
        model_id = self.transcription_options.model.plugin_model_id or ""
        fields = registered.options(model_id)
        values = engines.resolve_options(
            registered, model_id, self.transcription_options.plugin_options
        )
        self.transcription_options.plugin_options = values

        for option in fields:
            editor = create_config_editor(
                option, values.get(option.key, option.default), self.plugin_options_widget
            )
            label = QLabel(option.label or option.key, self.plugin_options_widget)
            if option.description:
                label.setToolTip(option.description)
                editor.setToolTip(option.description)
            connect_config_editor(
                option,
                editor,
                lambda option=option, editor=editor: self.on_plugin_option_changed(
                    option, editor
                ),
            )
            self._plugin_option_editors[option.key] = (option, editor)
            self.plugin_options_layout.addRow(label, editor)

        self.form_layout.setRowVisible(self.plugin_options_widget, len(fields) > 0)

    def _remember_plugin_selection(self, values: dict):
        engine_key = self.transcription_options.model.plugin_engine_id
        if engine_key:
            engines.save_options(engine_key, values)

    def on_plugin_model_changed(self, _index: int):
        model_id = self.plugin_model_combo_box.currentData()
        if model_id is None:
            return
        self.transcription_options.model.plugin_model_id = model_id
        self._remember_plugin_selection({_SAVED_MODEL_KEY: model_id})
        registered = self.transcription_options.model.plugin_engine()
        if registered is not None:
            saved = engines.load_saved_options(registered.key)
            self._populate_plugin_language(registered, saved, engine_changed=False)
            self._populate_plugin_options(registered)
        self.transcription_options_changed.emit(self.transcription_options)

    def on_plugin_language_changed(self, _index: int):
        language = self.plugin_language_combo_box.currentData()
        if language is None:
            return
        self.transcription_options.language = language or None
        self._remember_plugin_selection({_SAVED_LANGUAGE_KEY: language})
        self.transcription_options_changed.emit(self.transcription_options)

    def on_plugin_option_changed(self, option, editor):
        value = option.coerce(config_editor_value(option, editor))
        self.transcription_options.plugin_options[option.key] = value
        self._remember_plugin_selection({option.key: value})
        self.transcription_options_changed.emit(self.transcription_options)
