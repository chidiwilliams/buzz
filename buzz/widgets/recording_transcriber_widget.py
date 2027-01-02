import csv
import io
import os
import re
import enum
import time
import requests
import logging
import datetime
from buzz.sounddevice_compat import sounddevice
from enum import auto
from typing import Optional, Tuple, Any

from PyQt6.QtCore import QThread, Qt, QThreadPool, QTimer, pyqtSignal
from PyQt6.QtGui import QTextCursor, QCloseEvent, QColor
from PyQt6.QtWidgets import (
    QWidget,
    QVBoxLayout,
    QFormLayout,
    QHBoxLayout,
    QMessageBox,
    QApplication,
    QPushButton,
    QComboBox,
    QLabel,
    QSpinBox,
    QColorDialog
)

from buzz.dialogs import show_model_download_error_dialog
from buzz.locale import _
from buzz.model_loader import (
    ModelDownloader,
    TranscriptionModel,
    ModelType,
    WhisperModelSize
)
from buzz.store.keyring_store import get_password, Key
from buzz.recording import RecordingAmplitudeListener
from buzz.settings.settings import Settings
from buzz.settings.recording_transcriber_mode import RecordingTranscriberMode
from buzz.transcriber.recording_transcriber import RecordingTranscriber
from buzz.transcriber.transcriber import (
    TranscriptionOptions,
    Task,
)
from buzz.translator import Translator
from buzz.widgets.audio_devices_combo_box import AudioDevicesComboBox
from buzz.widgets.audio_meter_widget import AudioMeterWidget
from buzz.widgets.model_download_progress_dialog import ModelDownloadProgressDialog
from buzz.widgets.record_button import RecordButton
from buzz.widgets.text_display_box import TextDisplayBox
from buzz.widgets.transcriber.transcription_options_group_box import (
    TranscriptionOptionsGroupBox,
)
from buzz.widgets.presentation_window import PresentationWindow
from buzz.widgets.icon import NewWindowIcon, FullscreenIcon, ColorBackgroundIcon, TextColorIcon

REAL_CHARS_REGEX = re.compile(r'\w')
NO_SPACE_BETWEEN_SENTENCES = re.compile(r'([.!?。！？])([A-Z])')

# Shorter overlaps between chunks may be a coincidence, e.g. "pause" and "every" share an "e".
# Matches the shortest overlap find_common_part will report.
MIN_RELIABLE_OVERLAP = 5

# Scripts written without spaces between words: Thai, Lao, Myanmar, Khmer, and Chinese and
# Japanese with their punctuation and full width forms. Korean is not here as it uses spaces.
UNSPACED_SCRIPT_REGEX = re.compile(
    r'[\u0E00-\u0EFF\u1000-\u109F\u1780-\u17FF\u3000-\u30FF\u31F0-\u31FF'
    r'\u3400-\u4DBF\u4E00-\u9FFF\uF900-\uFAFF\uFF00-\uFF9F\U00020000-\U0003FFFF]'
)

# Punctuation that attaches to the word before it
CLOSING_PUNCTUATION = ".,!?:;%)]}…"


class RecordingTranscriberWidget(QWidget):
    current_status: "RecordingStatus"
    transcription_options: TranscriptionOptions
    selected_device_id: Optional[int]
    model_download_progress_dialog: Optional[ModelDownloadProgressDialog] = None
    transcriber: Optional[RecordingTranscriber] = None
    model_loader: Optional[ModelDownloader] = None
    transcription_thread: Optional[QThread] = None
    recording_amplitude_listener: Optional[RecordingAmplitudeListener] = None
    device_sample_rate: Optional[int] = None

    transcription_stopped = pyqtSignal()

    class RecordingStatus(enum.Enum):
        STOPPED = auto()
        RECORDING = auto()

    def __init__(
        self,
        parent: Optional[QWidget] = None,
        flags: Optional[Qt.WindowType] = None,
        custom_sounddevice: Optional[Any] = None,
    ) -> None:
        super().__init__(parent)
        self.sounddevice = custom_sounddevice or sounddevice

        self._init_environment(flags)
        self._init_state()
        model_types, default_language = self._load_settings()
        self._build_transcription_options(model_types, default_language)
        self._create_ui_widgets(model_types)
        self._build_layout()

    def _init_environment(self, flags: Optional[Qt.WindowType]) -> None:
        self.upload_url = os.getenv("BUZZ_UPLOAD_URL", "")
        if flags is not None:
            self.setWindowFlags(flags)

    def _init_state(self) -> None:
        self.translation_thread = None
        self.translator = None
        self.transcripts = []
        self.translations = []
        self.current_status = self.RecordingStatus.STOPPED
        self.setWindowTitle(_("Live Recording"))

    def _load_settings(self) -> tuple[list[ModelType], str]:
        self.settings = Settings()
        self.transcriber_mode = list(RecordingTranscriberMode)[
            self.settings.value(key=Settings.Key.RECORDING_TRANSCRIBER_MODE, default_value=0)]

        default_language = self.settings.value(
            key=Settings.Key.RECORDING_TRANSCRIBER_LANGUAGE, default_value=""
        )

        model_types = [
            model_type
            for model_type in ModelType
            if model_type.is_available()
        ]
        return model_types, default_language

    def _get_selected_model(self, model_types: list[ModelType]) -> Optional[TranscriptionModel]:
        default_model: Optional[TranscriptionModel] = None
        if len(model_types) > 0:
            default_model = TranscriptionModel(model_type=model_types[0])

        selected_model = self.settings.value(
            key=Settings.Key.RECORDING_TRANSCRIBER_MODEL,
            default_value=default_model,
        )

        if selected_model is None:
            selected_model = default_model
        elif selected_model.model_type == ModelType.PLUGIN:
            from buzz.plugins import engines

            registered = selected_model.plugin_engine()
            if registered is None or registered not in engines.list_engines(live=True):
                selected_model = default_model
        elif selected_model.model_type not in model_types:
            selected_model = default_model

        return selected_model

    def _build_transcription_options(self, model_types: list[ModelType], default_language: str) -> None:
        selected_model = self._get_selected_model(model_types)
        openai_access_token = get_password(key=Key.OPENAI_API_KEY)

        self.transcription_options = TranscriptionOptions(
            model=selected_model,
            task=self.settings.value(
                key=Settings.Key.RECORDING_TRANSCRIBER_TASK,
                default_value=Task.TRANSCRIBE,
            ),
            language=default_language if default_language != "" else None,
            openai_access_token=openai_access_token,
            initial_prompt=self.settings.value(
                key=Settings.Key.RECORDING_TRANSCRIBER_INITIAL_PROMPT, default_value=""
            ),
            word_level_timings=False,
            enable_llm_translation=self.settings.value(
                key=Settings.Key.RECORDING_TRANSCRIBER_ENABLE_LLM_TRANSLATION,
                default_value=False,
            ),
            llm_model=self.settings.value(
                key=Settings.Key.RECORDING_TRANSCRIBER_LLM_MODEL, default_value=""
            ),
            llm_prompt=self.settings.value(
                key=Settings.Key.RECORDING_TRANSCRIBER_LLM_PROMPT, default_value=""
            ),
            silence_threshold=self.settings.value(
                key=Settings.Key.RECORDING_TRANSCRIBER_SILENCE_THRESHOLD,
                default_value=0.0025,
            ),
            line_separator=self.settings.value(
                key=Settings.Key.RECORDING_TRANSCRIBER_LINE_SEPARATOR,
                default_value="\n\n",
            ),
            transcription_step=self.settings.value(
                key=Settings.Key.RECORDING_TRANSCRIBER_TRANSCRIPTION_STEP,
                default_value=3.5,
            ),
        )

    def _create_ui_widgets(self, model_types: list[ModelType]) -> None:
        self.audio_devices_combo_box = AudioDevicesComboBox(self)
        self.audio_devices_combo_box.device_changed.connect(self.on_device_changed)
        self.selected_device_id = self.audio_devices_combo_box.get_default_device_id()

        self.record_button = RecordButton(self)
        self.record_button.clicked.connect(self.on_record_button_clicked)
        self.reset_transcriber_controls()

        self.transcription_text_box = TextDisplayBox(self)
        self.transcription_text_box.setPlaceholderText(_("Click Record to begin..."))

        self.translation_text_box = TextDisplayBox(self)
        self.translation_text_box.setPlaceholderText(_("Waiting for AI translation..."))

        self.transcription_options_group_box = TranscriptionOptionsGroupBox(
            default_transcription_options=self.transcription_options,
            model_types=model_types,
            parent=self,
            show_recording_settings=True,
        )
        self.transcription_options_group_box.transcription_options_changed.connect(
            self.on_transcription_options_changed
        )
        self.transcription_options_group_box.advanced_settings_dialog.recording_mode_changed.connect(
            self.on_recording_mode_changed
        )
        self.transcription_options_group_box.advanced_settings_dialog.hide_unconfirmed_changed.connect(
            self.on_hide_unconfirmed_changed
        )

        self.audio_meter_widget = AudioMeterWidget(self)

        self.microphone_label = QLabel(_("Microphone:"))

    def _build_layout(self) -> None:
        layout = QVBoxLayout(self)

        recording_options_layout = QFormLayout()
        recording_options_layout.addRow(self.microphone_label, self.audio_devices_combo_box)

        record_button_layout = QHBoxLayout()
        record_button_layout.setContentsMargins(0, 4, 0, 8)
        record_button_layout.addWidget(self.audio_meter_widget, alignment=Qt.AlignmentFlag.AlignVCenter)
        record_button_layout.addWidget(self.record_button)

        layout.addWidget(self.transcription_options_group_box)
        layout.addLayout(recording_options_layout)
        layout.addLayout(record_button_layout)
        layout.addWidget(self.transcription_text_box)
        layout.addWidget(self.translation_text_box)

        if not self.transcription_options.enable_llm_translation:
            self.translation_text_box.hide()

        self.setLayout(layout)
        self.resize(700, 600)

        self.reset_recording_amplitude_listener()

        self._init_export_settings()
        self._init_presentation_and_copy_bars(layout)

    def _init_export_settings(self) -> None:
        self._closing = False
        self._close_waiting_threads = []
        self.transcript_export_file = None
        self.translation_export_file = None
        self.export_file_type = "txt"
        self.export_max_entries = 0
        self.hide_unconfirmed = self.settings.value(
            Settings.Key.RECORDING_TRANSCRIBER_HIDE_UNCONFIRMED, True
        )
        self.export_enabled = self.settings.value(
            key=Settings.Key.RECORDING_TRANSCRIBER_EXPORT_ENABLED,
            default_value=False,
        )

    def _init_presentation_and_copy_bars(self, layout: QVBoxLayout) -> None:
        self.presentation_window: Optional[PresentationWindow] = None

        self.presentation_options_bar = self.create_presentation_options_bar()
        layout.insertWidget(3, self.presentation_options_bar)
        self.presentation_options_bar.hide()
        self.copy_actions_bar = self.create_copy_actions_bar()
        layout.addWidget(self.copy_actions_bar)
        self.copy_actions_bar.hide()

    def create_presentation_options_bar(self) -> QWidget:
        """Crete the presentation options bar widget"""

        bar = QWidget(self)
        layout = QHBoxLayout(bar)
        layout.setContentsMargins(5, 5, 5, 5)
        layout.setSpacing(10)

        self.show_presentation_button = QPushButton(bar)
        self.show_presentation_button.setIcon(NewWindowIcon(bar))
        self.show_presentation_button.setToolTip(_("Show in new window"))
        self.show_presentation_button.clicked.connect(self.on_show_presentation_clicked)
        layout.addWidget(self.show_presentation_button)

        layout.addStretch() #Push other controls to the right

        text_size_label = QLabel(_("Text Size:"), bar)
        layout.addWidget(text_size_label)

        self.text_size_spinbox = QSpinBox(bar)
        self.text_size_spinbox.setRange(10, 100) #10pt to 100pt

        saved_text_size = self.settings.value(
            Settings.Key.PRESENTATION_WINDOW_TEXT_SIZE,
            24,
            int
        )
        self.text_size_spinbox.setValue(saved_text_size)
        self.text_size_spinbox.valueChanged.connect(self.on_text_size_changed)
        layout.addWidget(self.text_size_spinbox)

        #Theme selector
        theme_label = QLabel(_("Theme"), bar)
        layout.addWidget(theme_label)

        self.theme_combo = QComboBox(bar)
        self.theme_combo.addItems([_("Light"), _("Dark"), _("Custom")])
        #Load saved theme
        saved_theme = self.settings.value(
            Settings.Key.PRESENTATION_WINDOW_THEME,
            "light"
        )
        theme_index = {"light": 0, "dark": 1, "custom": 2}.get(saved_theme, 0)
        self.theme_combo.setCurrentIndex(theme_index)
        self.theme_combo.currentIndexChanged.connect(self.on_theme_changed)
        layout.addWidget(self.theme_combo)

        #Color buttons hidden first, show when custom is selected
        self.text_color_button = QPushButton(bar)
        self.text_color_button.setIcon(TextColorIcon(bar))
        self.text_color_button.setToolTip(_("Text Color"))
        self.text_color_button.clicked.connect(self.on_text_color_clicked)
        self.text_color_button.hide()

        if saved_theme == "custom":
            self.text_color_button.show()
        layout.addWidget(self.text_color_button)

        self.bg_color_button = QPushButton(bar)
        self.bg_color_button.setIcon(ColorBackgroundIcon(bar))
        self.bg_color_button.setToolTip(_("Background Color"))
        self.bg_color_button.clicked.connect(self.on_bg_color_clicked)
        self.bg_color_button.hide()
        if saved_theme == "custom":
            self.bg_color_button.show()
        layout.addWidget(self.bg_color_button)

        self.fullscreen_button = QPushButton(bar)
        self.fullscreen_button.setIcon(FullscreenIcon(bar))
        self.fullscreen_button.setToolTip(_("Fullscreen"))
        self.fullscreen_button.clicked.connect(self.on_fullscreen_clicked)
        self.fullscreen_button.setEnabled(False)
        layout.addWidget(self.fullscreen_button)

        return bar

    def create_copy_actions_bar(self) -> QWidget:
        """Create the copy actions bar widget"""
        bar = QWidget(self)
        layout = QHBoxLayout(bar)
        layout.setContentsMargins(5, 5, 5, 5)
        layout.setSpacing(10)

        layout.addStretch()  # Push button to the right

        self.copy_transcript_button = QPushButton(_("Copy"), bar)
        self.copy_transcript_button.setToolTip(_("Copy transcription to clipboard"))
        self.copy_transcript_button.clicked.connect(self.on_copy_transcript_clicked)
        layout.addWidget(self.copy_transcript_button)

        return bar

    def _reset_copy_button_later(self, msec: int):
        # A bound method rather than a lambda, so PyQt drops the timer when the
        # window is deleted instead of calling it on a deleted button
        QTimer.singleShot(msec, self._reset_copy_button_text)

    def _reset_copy_button_text(self):
        self.copy_transcript_button.setText(_("Copy"))

    def on_copy_transcript_clicked(self):
        """Handle copy transcript button click"""
        transcript_text = self.transcription_text_box.toPlainText().strip()

        if not transcript_text:
            self.copy_transcript_button.setText(_("Nothing to copy!"))
            self._reset_copy_button_later(1500)
            return

        app = QApplication.instance()
        if app is None:
            logging.warning("QApplication instance not available; clipboard disabled")
            self.copy_transcript_button.setText(_("Copy failed"))
            self._reset_copy_button_later(1500)
            return

        clipboard = app.clipboard()
        if clipboard is None:
            logging.warning("Clipboard not available")
            self.copy_transcript_button.setText(_("Copy failed"))
            self._reset_copy_button_later(1500)
            return

        try:
            clipboard.setText(transcript_text)
        except Exception as e:
            logging.warning("Clipboard error: %s", e)
            self.copy_transcript_button.setText(_("Copy failed"))
            self._reset_copy_button_later(1500)
            return

        self.copy_transcript_button.setText(_("Copied!"))
        self._reset_copy_button_later(2000)

    def on_show_presentation_clicked(self):
        """Handle click on 'Show in new window' button"""
        if self.presentation_window is None or not self.presentation_window.isVisible():
            #Create new presentation window
            self.presentation_window = PresentationWindow(self)
            self.presentation_window.show()

            #Enable fullscreen button
            self.fullscreen_button.setEnabled(True)

            #Sync current content to presentation window
            transcript_text = self.transcription_text_box.toPlainText()
            if transcript_text:
                self.presentation_window.update_transcripts(transcript_text)

            if self.transcription_options.enable_llm_translation:
                translation_text = self.translation_text_box.toPlainText()
                if translation_text:
                    self.presentation_window.update_translations(translation_text)
        else:
            #Window already open, bring to front
            self.presentation_window.raise_()
            self.presentation_window.activateWindow()

    def on_text_size_changed(self, value: int):
        """Handle text size change"""
        def save_settings():
            self.settings.set_value(Settings.Key.PRESENTATION_WINDOW_TEXT_SIZE, value)
            if self.presentation_window:
                # reload setting to apply new size
                self.presentation_window.load_settings()
        #Incase user drags slider, Debounce by waiting 100ms before saving
        QTimer.singleShot(100, save_settings)

    def on_theme_changed(self, index: int):
        """Handle theme selection change"""
        theme = ["light", "dark", "custom"]
        selected_theme = theme[index]
        self.settings.set_value(Settings.Key.PRESENTATION_WINDOW_THEME, selected_theme)

        #Show/hide color buttons based on selection
        if selected_theme == "custom":
            self.text_color_button.show()
            self.bg_color_button.show()
        else:
            self.text_color_button.hide()
            self.bg_color_button.hide()

        # Apply theme to presentation window
        if self.presentation_window:
            self.presentation_window.load_settings()

    def on_text_color_clicked(self):
        """Handle text color button click"""

        current_color = QColor(
            self.settings.value(
                Settings.Key.PRESENTATION_WINDOW_TEXT_COLOR,
                "#000000"
            )
        )

        color = QColorDialog.getColor(current_color, self, _("Select Text Color"))
        if color.isValid():
            color_hex = color.name()
            self.settings.set_value(Settings.Key.PRESENTATION_WINDOW_TEXT_COLOR, color_hex)
            if self.presentation_window:
                self.presentation_window.load_settings()

    def on_bg_color_clicked(self):
        """Handle background color button click"""

        current_color = QColor(
            self.settings.value(
                Settings.Key.PRESENTATION_WINDOW_BACKGROUND_COLOR,
                "#FFFFFF"
            )
        )

        color = QColorDialog.getColor(current_color, self, _("Select Background Color"))
        if color.isValid():
            color_hex = color.name()
            self.settings.set_value(Settings.Key.PRESENTATION_WINDOW_BACKGROUND_COLOR, color_hex)
            if self.presentation_window:
                self.presentation_window.load_settings()

    def on_fullscreen_clicked(self):
        """Handle fullscreen button click"""
        if self.presentation_window:
            self.presentation_window.toggle_fullscreen()

    def setup_for_export(self):
        export_folder = self.settings.value(
            key=Settings.Key.RECORDING_TRANSCRIBER_EXPORT_FOLDER,
            default_value="",
        )

        date_time_now = datetime.datetime.now().strftime("%d-%b-%Y %H-%M-%S")

        custom_template = self.settings.value(
            key=Settings.Key.RECORDING_TRANSCRIBER_EXPORT_FILE_NAME,
            default_value="",
        )
        export_file_name_template = custom_template if custom_template else Settings().get_default_export_file_template()

        self.export_file_type = self.settings.value(
            key=Settings.Key.RECORDING_TRANSCRIBER_EXPORT_FILE_TYPE,
            default_value="txt",
        )
        self.export_max_entries = self.settings.value(
            Settings.Key.RECORDING_TRANSCRIBER_EXPORT_MAX_ENTRIES, 0, int
        )
        self.hide_unconfirmed = self.settings.value(
            Settings.Key.RECORDING_TRANSCRIBER_HIDE_UNCONFIRMED, True
        )
        ext = ".csv" if self.export_file_type == "csv" else ".txt"

        export_file_name = (
                export_file_name_template.replace("{{ input_file_name }}", "live recording")
                .replace("{{ task }}", self.transcription_options.task.value)
                .replace("{{ language }}", self.transcription_options.language or "")
                .replace("{{ model_type }}", self.transcription_options.model.model_type.value)
                .replace("{{ model_size }}", self.transcription_options.model.whisper_model_size or "")
                .replace("{{ date_time }}", date_time_now)
                + ext
        )

        translated_ext = ".translated" + ext

        if not os.path.isdir(export_folder):
            self.export_enabled = False

        self.transcript_export_file = os.path.join(export_folder, export_file_name)
        self.translation_export_file = self.transcript_export_file.replace(ext, translated_ext)

        # Clear export files at the start of each recording session
        for path in (self.transcript_export_file, self.translation_export_file):
            if os.path.isfile(path):
                self.write_to_export_file(path, "", mode="w")

    def on_recording_mode_changed(self, mode: RecordingTranscriberMode):
        self.transcriber_mode = mode

    def on_hide_unconfirmed_changed(self, value: bool):
        self.hide_unconfirmed = value

    def on_transcription_options_changed(
        self, transcription_options: TranscriptionOptions
    ):
        self.transcription_options = transcription_options

        if self.transcription_options.enable_llm_translation:
            self.translation_text_box.show()
        else:
            self.translation_text_box.hide()

        self.reset_transcriber_controls()

    def reset_transcriber_controls(self):
        button_enabled = True
        if (self.transcription_options.model.model_type == ModelType.FASTER_WHISPER
                and self.transcription_options.model.whisper_model_size == WhisperModelSize.CUSTOM
                and self.transcription_options.model.hugging_face_model_id == ""):
            button_enabled = False

        if (self.transcription_options.model.model_type == ModelType.HUGGING_FACE
                and self.transcription_options.model.hugging_face_model_id == ""):
            button_enabled = False

        if not self.transcription_options.model.is_available():
            button_enabled = False

        if self._has_worker_threads():
            button_enabled = False

        self.record_button.setEnabled(button_enabled)

    def on_device_changed(self, device_id: int):
        self.selected_device_id = device_id
        self.reset_recording_amplitude_listener()

    def reset_recording_amplitude_listener(self):
        if self.recording_amplitude_listener is not None:
            self.recording_amplitude_listener.stop_recording()

        # Listening to audio will fail if there are no input devices
        if self.selected_device_id is None or self.selected_device_id == -1:
            return

        # Get the device sample rate before starting the listener as the PortAudio
        # function # fails if you try to get the device's settings while recording
        # is in progress.
        self.device_sample_rate = RecordingTranscriber.get_device_sample_rate(
            self.selected_device_id
        )
        logging.debug(f"Device sample rate: {self.device_sample_rate}")

        self.recording_amplitude_listener = RecordingAmplitudeListener(
            input_device_index=self.selected_device_id, parent=self
        )
        self.recording_amplitude_listener.amplitude_changed.connect(
            self.on_recording_amplitude_changed, Qt.ConnectionType.QueuedConnection
        )
        self.recording_amplitude_listener.average_amplitude_changed.connect(
            self.audio_meter_widget.update_average_amplitude, Qt.ConnectionType.QueuedConnection
        )
        self.recording_amplitude_listener.start_recording()

    def on_record_button_clicked(self):
        if self.current_status == self.RecordingStatus.STOPPED:
            # Stop amplitude listener and disconnect its signal before resetting
            # to prevent queued amplitude events from overriding the reset
            if self.recording_amplitude_listener is not None:
                self.recording_amplitude_listener.amplitude_changed.disconnect(
                    self.on_recording_amplitude_changed
                )
                self.recording_amplitude_listener.average_amplitude_changed.disconnect(
                    self.audio_meter_widget.update_average_amplitude
                )
                self.recording_amplitude_listener.stop_recording()
                self.recording_amplitude_listener = None
            self.audio_meter_widget.reset_amplitude()
            self.start_recording()
            self.current_status = self.RecordingStatus.RECORDING
            self.record_button.set_recording()
            self.transcription_options_group_box.setEnabled(False)
            self.audio_devices_combo_box.setEnabled(False)
            self.microphone_label.setEnabled(False)
            self.presentation_options_bar.show()
            self.copy_actions_bar.hide()

        else:  # RecordingStatus.RECORDING
            self.stop_recording()
            self.set_recording_status_stopped()
            self.presentation_options_bar.hide()

    def start_recording(self):
        self.record_button.setDisabled(True)
        self.transcripts = []
        self.translations = []

        if self.upload_url:
            try:
                requests.post(
                    url=self.upload_url,
                    json={"kind": "clear", "text": ""},
                    headers={'Content-Type': 'application/json'},
                    timeout=15
                )
            except Exception as e:
                logging.error(f"Clear upload failed: {str(e)}")

        self.transcription_text_box.clear()
        self.translation_text_box.clear()

        if self.export_enabled:
            self.setup_for_export()

        model_path = self.transcription_options.model.get_local_model_path()
        if model_path is not None:
            self.on_model_loaded(model_path)
            return

        self.model_loader = ModelDownloader(model=self.transcription_options.model)
        self.model_loader.signals.progress.connect(self.on_download_model_progress)
        self.model_loader.signals.error.connect(self.on_download_model_error)
        self.model_loader.signals.finished.connect(self.on_model_loaded)
        QThreadPool().globalInstance().start(self.model_loader)

    def on_model_loaded(self, model_path: str):
        self.reset_recording_controls()
        self.model_loader = None

        if model_path == "" and self.transcription_options.model.model_type not in (
            ModelType.OPEN_AI_WHISPER_API,
            ModelType.PLUGIN,
        ):
            self.on_transcriber_error("")
            logging.error("Model path is empty, cannot start recording.")
            return

        self.transcription_thread = QThread()

        self.transcriber = RecordingTranscriber(
            input_device_index=self.selected_device_id,
            sample_rate=self.device_sample_rate,
            transcription_options=self.transcription_options,
            model_path=model_path,
            sounddevice=self.sounddevice,
        )

        self.transcriber.moveToThread(self.transcription_thread)

        self.transcription_thread.started.connect(self.transcriber.start)
        self.transcription_thread.finished.connect(
            self._on_transcription_thread_finished
        )

        self.transcriber.transcription.connect(self.on_next_transcription)
        self.transcriber.amplitude_changed.connect(
            self.on_recording_amplitude_changed, Qt.ConnectionType.QueuedConnection
        )
        self.transcriber.average_amplitude_changed.connect(
            self.audio_meter_widget.update_average_amplitude, Qt.ConnectionType.QueuedConnection
        )
        self.transcriber.queue_size_changed.connect(
            self.audio_meter_widget.update_queue_size, Qt.ConnectionType.QueuedConnection
        )

        # Stop the separate amplitude listener to avoid two streams on the same device
        if self.recording_amplitude_listener is not None:
            self.recording_amplitude_listener.stop_recording()

        self.transcriber.finished.connect(self.on_transcriber_finished)
        self.transcriber.finished.connect(self.transcription_thread.quit)
        self.transcriber.finished.connect(self.transcriber.deleteLater)
        self.transcriber.finished.connect(lambda: setattr(self, 'transcriber', None))

        self.transcriber.error.connect(self.on_transcriber_error)
        self.transcriber.error.connect(self.transcription_thread.quit)
        self.transcriber.error.connect(self.transcriber.deleteLater)

        if self.transcription_options.enable_llm_translation:
            self.translation_thread = QThread()

            self.translator = Translator(
                self.transcription_options,
                self.transcription_options_group_box.advanced_settings_dialog,
            )

            self.translator.moveToThread(self.translation_thread)

            self.translation_thread.started.connect(self.translator.start)
            self.translation_thread.finished.connect(
                self._on_translation_thread_finished
            )

            self.translator.finished.connect(self.translation_thread.quit)
            self.translator.finished.connect(self.translator.deleteLater)
            self.translator.finished.connect(
                lambda: setattr(self, "translator", None)
            )

            self.translator.translation.connect(self.on_next_translation)

            self.translation_thread.start()

        self.transcription_thread.start()

    def on_download_model_progress(self, progress: Tuple[float, float]):
        (current_size, total_size) = progress

        if self.model_download_progress_dialog is None:
            self.model_download_progress_dialog = ModelDownloadProgressDialog(
                model_type=self.transcription_options.model.model_type, parent=self
            )
            self.model_download_progress_dialog.canceled.connect(
                self.on_cancel_model_progress_dialog
            )

        if self.model_download_progress_dialog is not None and total_size > 0:
            self.model_download_progress_dialog.set_value(
                fraction_completed=current_size / total_size
            )

    def set_recording_status_stopped(self):
        self.record_button.set_stopped()
        # Enabled once the worker threads finish, see _on_worker_thread_finished
        self.record_button.setEnabled(not self._has_worker_threads())
        self.current_status = self.RecordingStatus.STOPPED
        self.transcription_options_group_box.setEnabled(True)
        self.audio_devices_combo_box.setEnabled(True)
        self.microphone_label.setEnabled(True)
        self.presentation_options_bar.hide()
        self.copy_actions_bar.show() #added this here

    def on_download_model_error(self, error: str):
        self.reset_model_download()
        show_model_download_error_dialog(self, error)
        self.stop_recording()
        self.set_recording_status_stopped()
        self.reset_recording_amplitude_listener()
        self.record_button.setDisabled(False)

    @staticmethod
    def strip_newlines(text):
        return text.replace('\r\n', os.linesep).replace('\n', os.linesep)

    @staticmethod
    def filter_text(text: str):
        text = text.strip()

        if not REAL_CHARS_REGEX.search(text):
            return ""

        return text

    @staticmethod
    def write_to_export_file(file_path: str, content: str, mode: str = "a", retries: int = 5, delay: float = 0.2):
        """Write to an export file with retry logic for Windows file locking."""
        for attempt in range(retries):
            try:
                with open(file_path, mode, encoding='utf-8') as f:
                    f.write(content)
                return
            except PermissionError:
                if attempt < retries - 1:
                    time.sleep(delay)
                else:
                    logging.warning("Export write failed after %d retries: %s", retries, file_path)
            except OSError as e:
                logging.warning("Export write failed: %s", e)
                return

    @staticmethod
    def write_csv_export(file_path: str, text: str, max_entries: int):
        """Append a new column to a single-row CSV export file, applying max_entries limit."""
        existing_columns = []
        if os.path.isfile(file_path):
            try:
                with open(file_path, "r", encoding="utf-8-sig") as f:
                    raw = f.read()
                if raw.strip():
                    reader = csv.reader(io.StringIO(raw))
                    for row in reader:
                        existing_columns = row
                        break
            except OSError:
                pass
        existing_columns.append(text)
        if max_entries > 0:
            existing_columns = existing_columns[-max_entries:]
        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerow(existing_columns)
        for attempt in range(5):
            try:
                with open(file_path, "w", encoding='utf-8-sig') as f:
                    f.write(buf.getvalue())
                return
            except PermissionError:
                if attempt < 4:
                    time.sleep(0.2)
                else:
                    logging.warning("CSV export write failed after retries: %s", file_path)
            except OSError as e:
                logging.warning("CSV export write failed: %s", e)
                return

    @staticmethod
    def write_txt_export(file_path: str, text: str, mode: str, max_entries: int, line_separator: str):
        """Write to a TXT export file, applying max_entries limit when needed."""
        if mode == "a":
            RecordingTranscriberWidget.write_to_export_file(file_path, text + line_separator)
            if max_entries > 0 and os.path.isfile(file_path):
                raw = RecordingTranscriberWidget.read_export_file(file_path)
                parts = [p for p in raw.split(line_separator) if p]
                if len(parts) > max_entries:
                    parts = parts[-max_entries:]
                    RecordingTranscriberWidget.write_to_export_file(
                        file_path, line_separator.join(parts) + line_separator, mode="w"
                    )
        elif mode == "prepend":
            existing_content = ""
            if os.path.isfile(file_path):
                existing_content = RecordingTranscriberWidget.read_export_file(file_path)
            new_content = text + line_separator + existing_content
            if max_entries > 0:
                parts = [p for p in new_content.split(line_separator) if p]
                if len(parts) > max_entries:
                    parts = parts[:max_entries]
                new_content = line_separator.join(parts) + line_separator
            RecordingTranscriberWidget.write_to_export_file(file_path, new_content, mode="w")
        else:
            RecordingTranscriberWidget.write_to_export_file(file_path, text, mode=mode)

    @staticmethod
    def read_export_file(file_path: str, retries: int = 5, delay: float = 0.2) -> str:
        """Read an export file with retry logic for Windows file locking."""
        for attempt in range(retries):
            try:
                with open(file_path, "r", encoding='utf-8') as f:
                    return f.read()
            except PermissionError:
                if attempt < retries - 1:
                    time.sleep(delay)
                else:
                    logging.warning("Export read failed after %d retries: %s", retries, file_path)
            except OSError as e:
                logging.warning("Export read failed: %s", e)
                return ""
        return ""

    # Copilot magic implementation of a sliding window approach to find the common substring between two texts,
    # ignoring the initial differences.
    @staticmethod
    def find_common_part(text1: str, text2: str) -> str:
        """Return the text shared by the end of text1 and the start of text2.

        Merging drops what comes after it in text1 and before it in text2, usually half-heard
        words. So it has to be longer than what would be dropped. Otherwise it is likely just
        a phrase that is in both texts, and the words in between would be lost.
        """
        len1, len2 = len(text1), len(text2)
        best_score = 0
        common_part = ""

        lcsuff = [[0] * (len2 + 1) for _ in range(len1 + 1)]

        for i in range(1, len1 + 1):
            for j in range(1, len2 + 1):
                if text1[i - 1] == text2[j - 1]:
                    length = lcsuff[i][j] = lcsuff[i - 1][j - 1] + 1
                    if length >= MIN_RELIABLE_OVERLAP:
                        dropped = (len1 - i) + (j - length)
                        if length - dropped > best_score:
                            best_score = length - dropped
                            common_part = text1[i - length:i]

        return common_part

    @staticmethod
    def is_word_boundary(before: str, after: str) -> bool:
        """Whether a word can end with the text before and a new one start with the text after."""
        if not before or not after:
            return True
        if UNSPACED_SCRIPT_REGEX.match(before[-1]) or UNSPACED_SCRIPT_REGEX.match(after[0]):
            return True
        return not (before[-1].isalnum() and after[0].isalnum())

    @staticmethod
    def needs_space_between(text1: str, text2: str) -> bool:
        if not text1 or not text2:
            return False
        if text1[-1].isspace() or text2[0].isspace() or text2[0] in CLOSING_PUNCTUATION:
            return False
        return not (UNSPACED_SCRIPT_REGEX.match(text1[-1]) or UNSPACED_SCRIPT_REGEX.match(text2[0]))

    @staticmethod
    def merge_text_no_overlap(text1: str, text2: str) -> str:
        """Join two texts, without repeating the part where they overlap.

        Texts that do not overlap are separated with a space, if their script uses spaces.
        """
        is_word_boundary = RecordingTranscriberWidget.is_word_boundary

        overlap = 0
        for i in range(1, min(len(text1), len(text2)) + 1):
            if text1[-i:] != text2[:i]:
                continue
            # A short overlap counts only if it is made of whole words
            if i >= MIN_RELIABLE_OVERLAP or (
                is_word_boundary(text1[:-i], text2[:i]) and is_word_boundary(text2[:i], text2[i:])
            ):
                overlap = i

        if overlap == 0 and RecordingTranscriberWidget.needs_space_between(text1, text2):
            return f"{text1} {text2}"

        return text1 + text2[overlap:]

    def process_transcription_merge(self, text: str, texts, text_box, export_file):
        texts.append(text)

        # Possibly in future we want to tie this to some setting, to limit amount of data that needs
        # to be processed and exported. Value should not be less than ~10, so we have enough data to
        # work with.
        # if len(texts) > 20:
        #     del texts[:len(texts) - 20]

        # Remove possibly errorous parts from overlapping audio chunks
        last_common_length = None
        for i in range(len(texts) - 1):
            common_part = self.find_common_part(texts[i], texts[i + 1])
            if common_part:
                common_length = len(common_part)
                texts[i] = texts[i][:texts[i].rfind(common_part) + common_length]
                texts[i + 1] = texts[i + 1][texts[i + 1].find(common_part):]
                if i == len(texts) - 2:
                    last_common_length = common_length
            elif i == len(texts) - 2:
                last_common_length = None

        # When hiding unconfirmed: trim the last text to only the part confirmed by overlap
        # with the previous chunk. If no overlap found, drop the last text entirely.
        display_texts = list(texts)
        if self.hide_unconfirmed and len(display_texts) > 1:
            if last_common_length is not None:
                display_texts[-1] = display_texts[-1][:last_common_length]
            else:
                display_texts = display_texts[:-1]

        merged_texts = ""
        for text in display_texts:
            merged_texts = self.merge_text_no_overlap(merged_texts, text)

        merged_texts = NO_SPACE_BETWEEN_SENTENCES.sub(r'\1 \2', merged_texts)

        text_box.setPlainText(merged_texts)
        text_box.moveCursor(QTextCursor.MoveOperation.End)

        if self.export_enabled and export_file:
            if self.export_file_type == "csv":
                # For APPEND_AND_CORRECT mode, rewrite the whole CSV with all merged text as a single entry
                self.write_to_export_file(export_file, "", mode="w")
                self.write_csv_export(export_file, merged_texts, 0)
            else:
                self.write_to_export_file(export_file, merged_texts, mode="w")

    def on_next_transcription(self, text: str):
        text = self.filter_text(text)

        if len(text) == 0:
            return

        if self.translator is not None:
            self.translator.enqueue(text)

        if self.transcriber_mode == RecordingTranscriberMode.APPEND_BELOW:
            self.transcription_text_box.moveCursor(QTextCursor.MoveOperation.End)
            if len(self.transcription_text_box.toPlainText()) > 0:
                self.transcription_text_box.insertPlainText(self.transcription_options.line_separator)
            self.transcription_text_box.insertPlainText(text)
            self.transcription_text_box.moveCursor(QTextCursor.MoveOperation.End)

            if self.export_enabled and self.transcript_export_file:
                if self.export_file_type == "csv":
                    self.write_csv_export(self.transcript_export_file, text, self.export_max_entries)
                else:
                    self.write_txt_export(self.transcript_export_file, text, "a", self.export_max_entries, self.transcription_options.line_separator)

        elif self.transcriber_mode == RecordingTranscriberMode.APPEND_ABOVE:
            self.transcription_text_box.moveCursor(QTextCursor.MoveOperation.Start)
            self.transcription_text_box.insertPlainText(text)
            self.transcription_text_box.insertPlainText(self.transcription_options.line_separator)
            self.transcription_text_box.moveCursor(QTextCursor.MoveOperation.Start)

            if self.export_enabled and self.transcript_export_file:
                if self.export_file_type == "csv":
                    # For APPEND_ABOVE, prepend in CSV means inserting at beginning of columns
                    existing_columns = []
                    if os.path.isfile(self.transcript_export_file):
                        raw = self.read_export_file(self.transcript_export_file)
                        if raw.strip():
                            reader = csv.reader(io.StringIO(raw))
                            for row in reader:
                                existing_columns = row
                                break
                    new_columns = [text] + existing_columns
                    if self.export_max_entries > 0:
                        new_columns = new_columns[:self.export_max_entries]
                    buf = io.StringIO()
                    writer = csv.writer(buf)
                    writer.writerow(new_columns)
                    self.write_to_export_file(self.transcript_export_file, buf.getvalue(), mode="w")
                else:
                    self.write_txt_export(self.transcript_export_file, text, "prepend", self.export_max_entries, self.transcription_options.line_separator)

        elif self.transcriber_mode == RecordingTranscriberMode.APPEND_AND_CORRECT:
            self.process_transcription_merge(text, self.transcripts, self.transcription_text_box, self.transcript_export_file)

        #Update presentation window if it is open
        if self.presentation_window and self.presentation_window.isVisible():
            #Get current merged text from the translation box
            current_text = self.transcription_text_box.toPlainText()
            self.presentation_window.update_transcripts(current_text)

        # Upload to server
        if self.upload_url:
            try:
                requests.post(
                    url=self.upload_url,
                    json={
                        "kind": "transcript",
                        "text": text,
                        "mode": "replace" if self.transcriber_mode == RecordingTranscriberMode.APPEND_AND_CORRECT else "append"
                    },
                    headers={'Content-Type': 'application/json'},
                    timeout=15
                )
            except Exception as e:
                logging.error(f"Transcript upload failed: {str(e)}")

    def on_next_translation(self, text: str, _: Optional[int] = None):
        if len(text) == 0:
            return

        if self.transcriber_mode == RecordingTranscriberMode.APPEND_BELOW:
            self.translation_text_box.moveCursor(QTextCursor.MoveOperation.End)
            if len(self.translation_text_box.toPlainText()) > 0:
                self.translation_text_box.insertPlainText(self.transcription_options.line_separator)
            self.translation_text_box.insertPlainText(self.strip_newlines(text))
            self.translation_text_box.moveCursor(QTextCursor.MoveOperation.End)

            if self.export_enabled and self.translation_export_file:
                if self.export_file_type == "csv":
                    self.write_csv_export(self.translation_export_file, text, self.export_max_entries)
                else:
                    self.write_txt_export(self.translation_export_file, text, "a", self.export_max_entries, self.transcription_options.line_separator)

        elif self.transcriber_mode == RecordingTranscriberMode.APPEND_ABOVE:
            self.translation_text_box.moveCursor(QTextCursor.MoveOperation.Start)
            self.translation_text_box.insertPlainText(self.strip_newlines(text))
            self.translation_text_box.insertPlainText(self.transcription_options.line_separator)
            self.translation_text_box.moveCursor(QTextCursor.MoveOperation.Start)

            if self.export_enabled and self.translation_export_file:
                if self.export_file_type == "csv":
                    existing_columns = []
                    if os.path.isfile(self.translation_export_file):
                        raw = self.read_export_file(self.translation_export_file)
                        if raw.strip():
                            reader = csv.reader(io.StringIO(raw))
                            for row in reader:
                                existing_columns = row
                                break
                    new_columns = [text] + existing_columns
                    if self.export_max_entries > 0:
                        new_columns = new_columns[:self.export_max_entries]
                    buf = io.StringIO()
                    writer = csv.writer(buf)
                    writer.writerow(new_columns)
                    self.write_to_export_file(self.translation_export_file, buf.getvalue(), mode="w")
                else:
                    self.write_txt_export(self.translation_export_file, text, "prepend", self.export_max_entries, self.transcription_options.line_separator)

        elif self.transcriber_mode == RecordingTranscriberMode.APPEND_AND_CORRECT:
            self.process_transcription_merge(text, self.translations, self.translation_text_box, self.translation_export_file)

        if self.presentation_window and self.presentation_window.isVisible():
            current_translation = self.translation_text_box.toPlainText()
            self.presentation_window.update_translations(current_translation)

        # Upload to server
        if self.upload_url:
            try:
                requests.post(
                    url=self.upload_url,
                    json={
                        "kind": "translation",
                        "text": text,
                        "mode": "replace" if self.transcriber_mode == RecordingTranscriberMode.APPEND_AND_CORRECT else "append"
                    },
                    headers={'Content-Type': 'application/json'},
                    timeout=15
                )
            except Exception as e:
                logging.error(f"Translation upload failed: {str(e)}")

    def stop_recording(self):
        if self.transcriber is not None:
            self.transcriber.stop_recording()

        if self.translator is not None:
            self.translator.stop()

        # Disable record button until the transcription is actually stopped in the background
        self.record_button.setDisabled(True)

    def on_transcriber_finished(self):
        self.set_recording_status_stopped()
        # Restart amplitude listener now that the transcription stream is closed
        self.reset_recording_amplitude_listener()
        self.transcription_stopped.emit()

    def on_transcriber_error(self, error: str):
        if self.translator is not None:
            self.translator.stop()

        self.reset_record_button()
        self.set_recording_status_stopped()
        self.reset_recording_amplitude_listener()
        self.transcription_stopped.emit()
        QMessageBox.critical(
            self,
            "",
            _("An error occurred while starting a new recording:")
            + error
            + ". "
            + _(
                "Please check your audio devices or check the application logs for more information."
            ),
        )

    def on_cancel_model_progress_dialog(self):
        if self.model_loader is not None:
            self.model_loader.cancel()
        self.reset_model_download()
        self.set_recording_status_stopped()
        self.reset_recording_amplitude_listener()
        self.record_button.setDisabled(False)

    def reset_model_download(self):
        if self.model_download_progress_dialog is not None:
            self.model_download_progress_dialog.canceled.disconnect(
                self.on_cancel_model_progress_dialog
            )
            self.model_download_progress_dialog.close()
            self.model_download_progress_dialog = None

    def reset_recording_controls(self):
        # Clear text box placeholder because the first chunk takes a while to process
        self.transcription_text_box.setPlaceholderText("")
        self.reset_record_button()
        self.reset_model_download()

    def reset_record_button(self):
        self.record_button.setEnabled(True)

    def on_recording_amplitude_changed(self, amplitude: float):
        self.audio_meter_widget.update_amplitude(amplitude)

    def closeEvent(self, event: QCloseEvent) -> None:
        if self._closing:
            # Second call after deferred close — proceed normally
            self._do_close()
            super().closeEvent(event)
            return

        if (
            self.current_status == self.RecordingStatus.RECORDING
            or self.transcription_thread is not None
            or self.translation_thread is not None
        ):
            # Defer the close until the transcription and translation threads
            # finish to avoid blocking the GUI thread with a synchronous wait.
            # The window is deleted on close, so it must not go away while
            # either thread is still running.
            event.ignore()
            self._closing = True

            if self.model_loader is not None:
                self.model_loader.cancel()

            self.stop_recording()

            # Connect to QThread.finished — the transcriber C++ object may already
            # be scheduled for deletion via deleteLater() by this point.
            self._close_waiting_threads = []
            for thread in (self.transcription_thread, self.translation_thread):
                try:
                    if thread is not None and thread.isRunning():
                        self._close_waiting_threads.append(thread)
                        thread.finished.connect(self._on_close_thread_finished)
                except RuntimeError:
                    pass

            if not self._close_waiting_threads:
                self._on_close_transcriber_finished()
            return

        self._do_close()
        super().closeEvent(event)

    def _has_worker_threads(self) -> bool:
        """Whether threads of the last recording are still around.

        A chunk being transcribed or translated can't be interrupted, so they may
        outlive the recording by a while. Starting a new recording would replace
        the references to them, and Qt aborts the app if a running QThread is
        destroyed.
        """
        return self.transcription_thread is not None or self.translation_thread is not None

    @staticmethod
    def _dispose_thread(thread: Optional[QThread]):
        """Wait for the OS thread to exit and schedule deletion.

        QThread::finished is emitted before the OS thread fully exits, so we
        must call thread.wait() before dropping the last reference or calling
        deleteLater() — otherwise Qt destroys the C++ object while the thread
        is still in its final cleanup steps.
        """
        if thread is not None:
            try:
                thread.wait()
                thread.deleteLater()
            except RuntimeError:
                pass

    def _cleanup_transcription_thread(self):
        thread = self.transcription_thread
        self.transcription_thread = None
        self._dispose_thread(thread)

    def _on_transcription_thread_finished(self):
        self._cleanup_transcription_thread()
        self._on_worker_thread_finished()

    def _on_translation_thread_finished(self):
        thread = self.translation_thread
        self.translation_thread = None
        self._dispose_thread(thread)
        self._on_worker_thread_finished()

    def _on_worker_thread_finished(self):
        if self.current_status == self.RecordingStatus.STOPPED:
            self.reset_transcriber_controls()

    def _on_close_thread_finished(self):
        # A bound method rather than a lambda, so the connection goes away with
        # the window if it is deleted before the thread finishes
        thread = self.sender()
        # finished is emitted before the OS thread exits, see _dispose_thread
        try:
            thread.wait()
        except RuntimeError:
            pass

        if thread in self._close_waiting_threads:
            self._close_waiting_threads.remove(thread)
        if self._close_waiting_threads:
            return

        self._on_close_transcriber_finished()

    def _on_close_transcriber_finished(self):
        self._cleanup_transcription_thread()
        self.close()

    def _do_close(self):
        #Close presentation window if open
        if self.presentation_window:
            self.presentation_window.close()
            self.presentation_window = None

        if self.recording_amplitude_listener is not None:
            self.recording_amplitude_listener.stop_recording()
            self.recording_amplitude_listener.deleteLater()
            self.recording_amplitude_listener = None

        if self.translator is not None:
            self.translator.stop()

        if self.translation_thread is not None:
            # Just request quit — do not block the GUI thread waiting for it
            self.translation_thread.quit()

        self.settings.set_value(
            Settings.Key.RECORDING_TRANSCRIBER_LANGUAGE,
            self.transcription_options.language,
        )
        self.settings.set_value(
            Settings.Key.RECORDING_TRANSCRIBER_TASK, self.transcription_options.task
        )
        self.settings.set_value(
            Settings.Key.RECORDING_TRANSCRIBER_INITIAL_PROMPT,
            self.transcription_options.initial_prompt,
        )
        self.settings.set_value(
            Settings.Key.RECORDING_TRANSCRIBER_MODEL, self.transcription_options.model
        )
        self.settings.set_value(
            Settings.Key.RECORDING_TRANSCRIBER_ENABLE_LLM_TRANSLATION,
            self.transcription_options.enable_llm_translation,
        )
        self.settings.set_value(
            Settings.Key.RECORDING_TRANSCRIBER_LLM_MODEL,
            self.transcription_options.llm_model,
        )
        self.settings.set_value(
            Settings.Key.RECORDING_TRANSCRIBER_LLM_PROMPT,
            self.transcription_options.llm_prompt,
        )
        self.settings.set_value(
            Settings.Key.RECORDING_TRANSCRIBER_SILENCE_THRESHOLD,
            self.transcription_options.silence_threshold,
        )
        self.settings.set_value(
            Settings.Key.RECORDING_TRANSCRIBER_LINE_SEPARATOR,
            self.transcription_options.line_separator,
        )
        self.settings.set_value(
            Settings.Key.RECORDING_TRANSCRIBER_TRANSCRIPTION_STEP,
            self.transcription_options.transcription_step,
        )
