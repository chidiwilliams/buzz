import re
import requests
from typing import Optional
from platformdirs import user_documents_dir

from PyQt6.QtCore import QRunnable, QObject, pyqtSignal, QThreadPool, QLocale
from PyQt6.QtWidgets import (
    QWidget,
    QFormLayout,
    QPushButton,
    QMessageBox,
    QCheckBox,
    QHBoxLayout,
    QFileDialog,
    QSpinBox,
    QComboBox,
    QLabel,
    QSizePolicy,
    QSystemTrayIcon,
)
from PyQt6.QtGui import QIcon
from openai import AuthenticationError, OpenAI

from buzz.settings.settings import Settings
from buzz.store.keyring_store import get_password, Key
from buzz.transcriber import openai_transcription
from buzz.widgets.line_edit import LineEdit
from buzz.widgets.openai_api_key_line_edit import OpenAIAPIKeyLineEdit
from buzz.locale import _
from buzz.paths import resolve_document_portal_path
from buzz.widgets.system_tray import is_minimize_to_tray_supported
from buzz.widgets.icon import INFO_ICON_PATH
from buzz.settings.recording_transcriber_mode import RecordingTranscriberMode

BASE64_PATTERN = re.compile(r'^[A-Za-z0-9+/=_-]*$')

ui_locales = {
    "en_US": _("English"),
    "ca_ES": _("Catalan"),
    "da_DK": _("Danish"),
    "nl": _("Dutch"),
    "fr": _("French"),
    "de_DE": _("German"),
    "es_ES": _("Spanish"),
    "it_IT": _("Italian"),
    "ja_JP": _("Japanese"),
    "ko_KR": _("Korean"),
    "lv_LV": _("Latvian"),
    "pl_PL": _("Polish"),
    "pt_BR": _("Portuguese (Brazil)"),
    "ru": _("Russian"),
    "tr_TR": _("Turkish"),
    "uk_UA": _("Ukrainian"),
    "zh_CN": _("Chinese (Simplified)"),
    "zh_TW": _("Chinese (Traditional)")
}


class GeneralPreferencesWidget(QWidget):
    openai_api_key_changed = pyqtSignal(str)

    def __init__(
        self,
        parent: Optional[QWidget] = None,
    ):
        super().__init__(parent)

        self.settings = Settings()

        self.openai_api_key = get_password(Key.OPENAI_API_KEY)

        layout = QFormLayout(self)

        self.ui_language_combo_box = QComboBox(self)
        self.ui_language_combo_box.addItems(ui_locales.values())
        system_locale = self.settings.value(Settings.Key.UI_LOCALE, QLocale().name())
        locale_index = 0
        for i, (code, language) in enumerate(ui_locales.items()):
            if code == system_locale:
                locale_index = i
                break
        self.ui_language_combo_box.setCurrentIndex(locale_index)
        self.ui_language_combo_box.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.ui_language_combo_box.currentIndexChanged.connect(self.on_language_changed)

        self.ui_locale_layout = QHBoxLayout()
        self.ui_locale_layout.setContentsMargins(0, 0, 0, 0)
        self.ui_locale_layout.setSpacing(0)
        self.ui_locale_layout.addWidget(self.ui_language_combo_box)

        self.load_note_tooltip_icon = QLabel()
        self.load_note_tooltip_icon.setPixmap(QIcon(INFO_ICON_PATH).pixmap(23, 23))
        self.load_note_tooltip_icon.setToolTip(_("Restart required!"))
        self.load_note_tooltip_icon.setVisible(False)
        self.ui_locale_layout.addWidget(self.load_note_tooltip_icon)

        layout.addRow(_("Ui Language"), self.ui_locale_layout)

        self.font_size_spin_box = QSpinBox(self)
        self.font_size_spin_box.setMinimum(8)
        self.font_size_spin_box.setMaximum(32)
        self.font_size_spin_box.setValue(self.font().pointSize())
        self.font_size_spin_box.valueChanged.connect(self.on_font_size_changed)

        layout.addRow(_("Font Size"), self.font_size_spin_box)

        tray_available = QSystemTrayIcon.isSystemTrayAvailable()
        self.minimize_to_tray_checkbox = QCheckBox(_("Minimize to system tray"))
        self.minimize_to_tray_checkbox.setObjectName("MinimizeToTrayCheckbox")
        self.minimize_to_tray_checkbox.setChecked(
            self.settings.value(Settings.Key.MINIMIZE_TO_TRAY, False)
        )
        self.minimize_to_tray_checkbox.setEnabled(tray_available)
        self.minimize_to_tray_checkbox.toggled.connect(
            lambda enabled: self.settings.set_value(Settings.Key.MINIMIZE_TO_TRAY, enabled)
        )
        if is_minimize_to_tray_supported():
            layout.addRow("", self.minimize_to_tray_checkbox)
        else:
            self.minimize_to_tray_checkbox.hide()

        self.close_to_tray_checkbox = QCheckBox(_("Close to system tray"))
        self.close_to_tray_checkbox.setObjectName("CloseToTrayCheckbox")
        self.close_to_tray_checkbox.setChecked(
            self.settings.value(Settings.Key.CLOSE_TO_TRAY, False)
        )
        self.close_to_tray_checkbox.setEnabled(tray_available)
        self.close_to_tray_checkbox.setToolTip(
            _("Keep Buzz running when the main window is closed. Use Quit in the tray menu to exit.")
        )
        self.close_to_tray_checkbox.toggled.connect(
            lambda enabled: self.settings.set_value(Settings.Key.CLOSE_TO_TRAY, enabled)
        )
        layout.addRow("", self.close_to_tray_checkbox)

        self.openai_api_key_line_edit = OpenAIAPIKeyLineEdit(self.openai_api_key, self)
        self.openai_api_key_line_edit.key_changed.connect(
            self.on_openai_api_key_changed
        )
        self.openai_api_key_line_edit.focus_out.connect(self.on_openai_api_key_focus_out)
        self.openai_api_key_line_edit.setMinimumWidth(200)

        self.test_openai_api_key_button = QPushButton(_("Test"))
        self.test_openai_api_key_button.clicked.connect(
            self.on_click_test_openai_api_key_button
        )
        self.update_test_openai_api_key_button()

        layout.addRow(_("OpenAI API key"), self.openai_api_key_line_edit)
        layout.addRow("", self.test_openai_api_key_button)

        self.custom_openai_base_url = self.settings.value(
            key=Settings.Key.CUSTOM_OPENAI_BASE_URL, default_value=""
        )

        self.custom_openai_base_url_line_edit = LineEdit(self.custom_openai_base_url, self)
        self.custom_openai_base_url_line_edit.textChanged.connect(
            self.on_custom_openai_base_url_changed
        )
        self.custom_openai_base_url_line_edit.setMinimumWidth(200)
        self.custom_openai_base_url_line_edit.setPlaceholderText("https://api.openai.com/v1")
        layout.addRow(_("OpenAI base url"), self.custom_openai_base_url_line_edit)

        self.openai_api_model = self.settings.value(
            key=Settings.Key.OPENAI_API_MODEL, default_value=""
        )

        self.openai_api_model_line_edit = LineEdit(self.openai_api_model, self)
        self.openai_api_model_line_edit.textChanged.connect(
            self.on_openai_api_model_changed
        )
        self.openai_api_model_line_edit.setMinimumWidth(200)
        self.update_openai_api_model_placeholder()
        layout.addRow(_("OpenAI API model"), self.openai_api_model_line_edit)

        default_export_file_name = self.settings.get_default_export_file_template()

        default_export_file_name_line_edit = LineEdit(default_export_file_name, self)
        default_export_file_name_line_edit.textChanged.connect(
            self.on_default_export_file_name_changed
        )
        default_export_file_name_line_edit.setMinimumWidth(200)
        layout.addRow(_("Default export file name"), default_export_file_name_line_edit)

        self.recording_export_enabled = self.settings.value(
            key=Settings.Key.RECORDING_TRANSCRIBER_EXPORT_ENABLED, default_value=False
        )

        self.export_enabled_checkbox = QCheckBox(_("Enable live recording transcription export"))
        self.export_enabled_checkbox.setChecked(self.recording_export_enabled)
        self.export_enabled_checkbox.setObjectName("EnableRecordingExportCheckbox")
        self.export_enabled_checkbox.stateChanged.connect(self.on_recording_export_enable_changed)
        layout.addRow("", self.export_enabled_checkbox)

        self.recording_export_folder_browse_button = QPushButton(_("Browse"))
        self.recording_export_folder_browse_button.clicked.connect(self.on_click_browse_export_folder)
        self.recording_export_folder_browse_button.setObjectName("RecordingExportFolderBrowseButton")

        recording_export_folder = self.settings.value(
            key=Settings.Key.RECORDING_TRANSCRIBER_EXPORT_FOLDER, default_value=user_documents_dir()
        )

        recording_export_folder_row = QHBoxLayout()
        self.recording_export_folder_line_edit = LineEdit(recording_export_folder, self)
        self.recording_export_folder_line_edit.textChanged.connect(self.on_recording_export_folder_changed)
        self.recording_export_folder_line_edit.setObjectName("RecordingExportFolderLineEdit")

        self.recording_export_folder_line_edit.setEnabled(self.recording_export_enabled)
        self.recording_export_folder_browse_button.setEnabled(self.recording_export_enabled)

        recording_export_folder_row.addWidget(self.recording_export_folder_line_edit)
        recording_export_folder_row.addWidget(self.recording_export_folder_browse_button)

        layout.addRow(_("Export folder"), recording_export_folder_row)

        self.recording_transcriber_mode = QComboBox(self)
        for mode in RecordingTranscriberMode:
            self.recording_transcriber_mode.addItem(mode.value)

        self.recording_transcriber_mode.setCurrentIndex(
            self.settings.value(Settings.Key.RECORDING_TRANSCRIBER_MODE, 0)
        )
        self.recording_transcriber_mode.currentIndexChanged.connect(self.on_recording_transcriber_mode_changed)

        layout.addRow(_("Live recording mode"), self.recording_transcriber_mode)

        export_note_label = QLabel(
            _("Note: Live recording export settings will be moved to the Advanced Settings in the Live Recording screen in a future version."),
            self,
        )
        export_note_label.setWordWrap(True)
        export_note_label.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        layout.addRow("", export_note_label)

        self.reduce_gpu_memory_enabled = self.settings.value(
            key=Settings.Key.REDUCE_GPU_MEMORY, default_value=False
        )

        self.reduce_gpu_memory_checkbox = QCheckBox(_("Use 8-bit quantization to reduce memory usage"))
        self.reduce_gpu_memory_checkbox.setChecked(self.reduce_gpu_memory_enabled)
        self.reduce_gpu_memory_checkbox.setObjectName("ReduceGPUMemoryCheckbox")
        self.reduce_gpu_memory_checkbox.setToolTip(
            _("Applies to Huggingface and Faster Whisper models. "
              "Reduces GPU memory usage but may slightly decrease transcription quality.")
        )
        self.reduce_gpu_memory_checkbox.stateChanged.connect(self.on_reduce_gpu_memory_changed)
        layout.addRow(_("Reduce GPU RAM"), self.reduce_gpu_memory_checkbox)

        self.force_cpu_enabled = self.settings.value(
            key=Settings.Key.FORCE_CPU, default_value=False
        )

        self.force_cpu_checkbox = QCheckBox(_("Use only CPU and disable GPU acceleration"))
        self.force_cpu_checkbox.setChecked(self.force_cpu_enabled)
        self.force_cpu_checkbox.setObjectName("ForceCPUCheckbox")
        self.force_cpu_checkbox.setToolTip(_("Set this if larger models do not fit your GPU memory and Buzz crashes"))
        self.force_cpu_checkbox.stateChanged.connect(self.on_force_cpu_changed)
        layout.addRow(_("Disable GPU"), self.force_cpu_checkbox)

        self.prevent_sleep_checkbox = QCheckBox(
            _("Prevent system sleep while transcriptions are queued")
        )
        self.prevent_sleep_checkbox.setChecked(
            self.settings.value(
                key=Settings.Key.PREVENT_SLEEP_WHILE_TRANSCRIBING,
                default_value=True,
            )
        )
        self.prevent_sleep_checkbox.setObjectName("PreventSleepCheckbox")
        self.prevent_sleep_checkbox.stateChanged.connect(
            self.on_prevent_sleep_changed
        )
        layout.addRow("", self.prevent_sleep_checkbox)

        self.setLayout(layout)

    def on_default_export_file_name_changed(self, text: str):
        self.settings.set_value(Settings.Key.DEFAULT_EXPORT_FILE_NAME, text)

    def update_test_openai_api_key_button(self):
        self.test_openai_api_key_button.setEnabled(len(self.openai_api_key) > 0)

    def on_click_test_openai_api_key_button(self):
        self.test_openai_api_key_button.setEnabled(False)

        job = ValidateOpenAIApiKeyJob(api_key=self.openai_api_key)
        job.signals.success.connect(self.on_test_openai_api_key_success)
        job.signals.failed.connect(self.on_test_openai_api_key_failure)
        job.setAutoDelete(True)

        thread_pool = QThreadPool.globalInstance()
        thread_pool.start(job)

    def on_test_openai_api_key_success(self):
        self.test_openai_api_key_button.setEnabled(True)
        QMessageBox.information(
            self,
            _("OpenAI API Key Test"),
            _("Your API key is valid. Buzz will use this key to perform OpenAI API transcriptions and AI translations."),
        )

    def on_test_openai_api_key_failure(self, error: str):
        self.test_openai_api_key_button.setEnabled(True)
        QMessageBox.warning(self, _("OpenAI API Key Test"), error)

    def on_openai_api_key_changed(self, key: str):
        self.openai_api_key = key
        self.update_test_openai_api_key_button()
        self.openai_api_key_changed.emit(key)

    def on_openai_api_key_focus_out(self):
        if not BASE64_PATTERN.match(self.openai_api_key):
            QMessageBox.warning(
                self,
                _("Invalid API key"),
                _("API supports only base64 characters (A-Za-z0-9+/=_-). Other characters in API key may cause errors."),
            )

    def on_custom_openai_base_url_changed(self, text: str):
        self.custom_openai_base_url = text
        self.settings.set_value(Settings.Key.CUSTOM_OPENAI_BASE_URL, text)
        self.update_openai_api_model_placeholder()

    def update_openai_api_model_placeholder(self):
        """Show the model used when the field is empty. Other servers than
        OpenAI know the whisper-1 name."""
        self.openai_api_model_line_edit.setPlaceholderText(
            openai_transcription.default_model(self.custom_openai_base_url)
        )

    def on_openai_api_model_changed(self, text: str):
        self.settings.set_value(Settings.Key.OPENAI_API_MODEL, text)

    def on_recording_export_enable_changed(self, state: int):
        self.recording_export_enabled = state == 2

        self.recording_export_folder_line_edit.setEnabled(self.recording_export_enabled)
        self.recording_export_folder_browse_button.setEnabled(self.recording_export_enabled)

        self.settings.set_value(
            Settings.Key.RECORDING_TRANSCRIBER_EXPORT_ENABLED,
            self.recording_export_enabled,
        )

    def on_click_browse_export_folder(self):
        folder = resolve_document_portal_path(
            QFileDialog.getExistingDirectory(self, _("Select Export Folder"))
        )
        if not folder:
            return
        self.recording_export_folder_line_edit.setText(folder)
        self.on_recording_export_folder_changed(folder)

    def on_recording_export_folder_changed(self, folder):
        self.settings.set_value(
            Settings.Key.RECORDING_TRANSCRIBER_EXPORT_FOLDER,
            folder,
        )

    def on_language_changed(self, index):
        selected_language = self.ui_language_combo_box.itemText(index)
        locale_code = next((code for code, lang in ui_locales.items() if lang == selected_language), "en_US")

        self.load_note_tooltip_icon.setVisible(True)

        self.settings.set_value(Settings.Key.UI_LOCALE, locale_code)

    def on_font_size_changed(self, value):
        from buzz.widgets.application import Application
        font = self.font()
        font.setPointSize(value)
        self.setFont(font)
        Application.instance().setFont(font)

        self.settings.set_value(Settings.Key.FONT_SIZE, value)

    def on_recording_transcriber_mode_changed(self, value):
        self.settings.set_value(Settings.Key.RECORDING_TRANSCRIBER_MODE, value)

    def on_force_cpu_changed(self, state: int):
        import os
        self.force_cpu_enabled = state == 2
        self.settings.set_value(Settings.Key.FORCE_CPU, self.force_cpu_enabled)

        if self.force_cpu_enabled:
            os.environ["BUZZ_FORCE_CPU"] = "true"
        else:
            os.environ.pop("BUZZ_FORCE_CPU", None)

    def on_reduce_gpu_memory_changed(self, state: int):
        import os
        self.reduce_gpu_memory_enabled = state == 2
        self.settings.set_value(Settings.Key.REDUCE_GPU_MEMORY, self.reduce_gpu_memory_enabled)

        if self.reduce_gpu_memory_enabled:
            os.environ["BUZZ_REDUCE_GPU_MEMORY"] = "true"
        else:
            os.environ.pop("BUZZ_REDUCE_GPU_MEMORY", None)

    def on_prevent_sleep_changed(self, state: int):
        self.settings.set_value(
            Settings.Key.PREVENT_SLEEP_WHILE_TRANSCRIBING,
            state == 2,
        )


class ValidateOpenAIApiKeyJob(QRunnable):
    class Signals(QObject):
        success = pyqtSignal()
        failed = pyqtSignal(str)

    def __init__(self, api_key: str):
        super().__init__()
        self.api_key = api_key
        self.signals = self.Signals()

    def run(self):
        settings = Settings()
        custom_openai_base_url = settings.value(
            key=Settings.Key.CUSTOM_OPENAI_BASE_URL, default_value=""
        )

        if custom_openai_base_url:
            try:
                if not custom_openai_base_url.endswith("/"):
                    custom_openai_base_url += "/"

                headers = {
                    "Authorization": f"Bearer {self.api_key}",
                    "Content-Type": "application/json"
                }

                response = requests.get(custom_openai_base_url + "models", headers=headers, timeout=5)

                if response.status_code != 200:
                    self.signals.failed.emit(
                        _("OpenAI API returned invalid response. Please check the API url or your key. "
                          "Transcription and translation may still work if the API does not support key validation.")
                    )
                    return
            except requests.exceptions.RequestException as exc:
                self.signals.failed.emit(str(exc))
                return

        try:
            client = OpenAI(
                api_key=self.api_key,
                base_url=custom_openai_base_url if custom_openai_base_url else None,
                timeout=15,
            )
            client.models.list()
            self.signals.success.emit()
        except AuthenticationError as exc:
            self.signals.failed.emit(exc.body["message"])
