import os
import logging
import platform
import re
from unicodedata import normalize
from typing import Optional
from uuid import UUID

from PyQt6 import sip
from PyQt6.QtCore import Qt, QThread, pyqtSignal, QTimer, QEvent, QRegularExpression
from PyQt6.QtGui import QColor, QFont, QPalette, QTextCharFormat, QTextCursor
from PyQt6.QtSql import QSqlRecord
from PyQt6.QtWidgets import (
    QWidget,
    QVBoxLayout,
    QHBoxLayout,
    QToolButton,
    QLabel,
    QMessageBox,
    QLineEdit,
    QPushButton,
    QFrame,
    QCheckBox,
    QComboBox,
    QScrollArea,
    QSizePolicy,
    QStackedWidget,
    QSplitter,
    QApplication,
    QAbstractItemDelegate,
    QAbstractItemView,
)

from buzz.locale import _
from buzz.db.entity.transcription import Transcription
from buzz.db.service.transcription_service import TranscriptionService
from buzz.paths import file_path_as_title
from buzz.speaker_transcript import (
    SPEAKER_COLORS,
    group_speaker_segments,
)
from buzz.settings.shortcuts import Shortcuts
from buzz.settings.shortcut import Shortcut
from buzz.settings.settings import Settings
from buzz.store.keyring_store import get_password, Key
from buzz.transcriber.file_transcriber import is_video_file
from buzz.widgets.audio_player import AudioPlayer
from buzz.widgets.video_player import VideoPlayer
from buzz.widgets.icon import (
    FileDownloadIcon,
    TranslateIcon,
    ResizeIcon,
    ScrollToCurrentIcon,
    VisibilityIcon,
    SpeakerIdentificationIcon,
)
from buzz.translator import Translator
from buzz.widgets.text_display_box import TextDisplayBox
from buzz.widgets.toolbar import ToolBar
from buzz.transcriber.transcriber import (
    TranscriptionOptions,
    segment_separator,
    strip_segment_text,
)
from buzz.widgets.transcriber.advanced_settings_dialog import AdvancedSettingsDialog
from buzz.widgets.transcription_viewer.export_transcription_menu import (
    ExportTranscriptionMenu,
)
from buzz.widgets.preferences_dialog.models.file_transcription_preferences import (
    FileTranscriptionPreferences,
)
from buzz.widgets.transcription_viewer.transcription_segments_editor_widget import (
    TranscriptionSegmentsEditorWidget,
)
from buzz.widgets.transcription_viewer.transcription_view_mode_tool_button import (
    TranscriptionViewModeToolButton,
    ViewMode
)
from buzz.widgets.transcription_viewer.transcription_resizer_widget import TranscriptionResizerWidget

# Underlying libs do not support intel Macs
if not (platform.system() == "Darwin" and platform.machine() == "x86_64"):
    from buzz.widgets.transcription_viewer.speaker_identification_widget import SpeakerIdentificationWidget


def _document_query(text: str) -> str | QRegularExpression:
    """Match composed and decomposed characters in place.

    Qt then returns offsets in the original document. Covers any character
    with a canonical decomposition, e.g. Hangul 한, Latvian ā, Vietnamese ệ,
    Japanese が, Cyrillic й, Arabic أ.
    """
    composed = normalize("NFC", text)
    if all(normalize("NFD", char) == char for char in composed):
        return text

    parts = []
    for char in composed:
        decomposed = normalize("NFD", char)
        if decomposed == char:
            parts.append(re.escape(char))
            continue
        # An open Hangul syllable must not match the start of one with a final consonant.
        suffix = "(?![\u11a8-\u11c2])" if "가" <= char <= "힣" and len(decomposed) == 2 else ""
        parts.append(f"(?:{re.escape(char)}|{re.escape(decomposed)}){suffix}")
    return QRegularExpression("".join(parts))


class TranscriptionViewerWidget(QWidget):
    AUDIO_PLAYER_MAX_HEIGHT = 80
    MINIMUM_WIDTH = 800
    resize_button_clicked = pyqtSignal()
    # Emitted once when the viewer closes: the transcription id and whether
    # the transcript was changed while the viewer was open
    viewer_closed = pyqtSignal(UUID, bool)
    transcription: Transcription
    settings = Settings()

    def __init__(
        self,
        transcription: Transcription,
        transcription_service: TranscriptionService,
        shortcuts: Shortcuts,
        parent: Optional["QWidget"] = None,
        flags: Qt.WindowType = Qt.WindowType.Widget,
        transcriptions_updated_signal: Optional[pyqtSignal] = None,
    ) -> None:
        super().__init__(parent, flags)
        self.transcription = transcription
        self.transcription_service = transcription_service
        self.shortcuts = shortcuts

        self.setMinimumWidth(self.MINIMUM_WIDTH)
        self.setMinimumHeight(500)
        self.setWindowTitle(file_path_as_title(transcription.file))

        self.transcription_resizer_dialog = None
        self.speaker_identification_dialog = None
        self.speaker_identification_button = None
        self.transcriptions_updated_signal = transcriptions_updated_signal
        # Whether the transcript was changed while this viewer was open
        self.modified = False
        self._viewer_closed_emitted = False

        self.translation_thread = None
        self.translator = None
        self.translation_requested = False
        self.queued_translations = 0
        self.received_translations = 0
        self.failed_translations = 0
        self.view_mode = ViewMode.TIMESTAMPS

        self._init_search_debounce()
        self._load_segments_and_settings()

        self.openai_access_token = get_password(Key.OPENAI_API_KEY)
        preferences = self.load_preferences()
        (
            self.transcription_options,
            self.file_transcription_options,
        ) = preferences.to_transcription_options(
            openai_access_token=self.openai_access_token,
        )

        self._setup_translation()
        self._setup_table_widget()
        self._setup_speaker_filter()
        self._setup_media_players()
        self._setup_current_segment_frame()
        self._setup_toolbar()
        self._setup_speaker_identification_monitoring()
        self._finalize_ui()

    def _init_search_debounce(self):
        self.search_text = ""
        self.current_search_index = 0
        self.search_results = []
        self.search_debounce_timer = QTimer()
        self.search_debounce_timer.setSingleShot(True)
        self.search_debounce_timer.timeout.connect(self.perform_search)

    def _load_segments_and_settings(self):
        self.segment_looping_enabled = self.settings.settings.value(
            "transcription_viewer/segment_looping_enabled", False, type=bool)
        self.playback_controls_visible = self.settings.settings.value(
            "transcription_viewer/playback_controls_visible", False, type=bool)
        self.find_widget_visible = self.settings.settings.value(
            "transcription_viewer/find_widget_visible", False, type=bool)
        self.currently_selected_segment = None
        segments = self.transcription_service.get_transcription_segments(
            transcription_id=self.transcription.id_as_uuid
        )
        self.has_translations = any(segment.translation.strip()
                                    for segment in segments)
        self.has_speakers = any(segment.speaker.strip() for segment in segments)

    def _setup_translation(self):
        self.transcription_options_dialog = AdvancedSettingsDialog(
            transcription_options=self.transcription_options, parent=self
        )
        self.transcription_options_dialog.transcription_options_changed.connect(
            self.on_transcription_options_changed
        )
        self.transcription_options_dialog.accepted.connect(
            self.on_translation_settings_accepted
        )
        self.transcription_options_dialog.rejected.connect(
            self.on_translation_settings_rejected
        )
        self.translator = Translator(
            self.transcription_options,
            self.transcription_options_dialog,
        )
        self.translation_thread = QThread()
        self.translator.moveToThread(self.translation_thread)
        self.translator.translation.connect(self.on_translation_received)
        self.translation_thread.started.connect(self.translator.start)
        self.translation_thread.start()

    def _setup_table_widget(self):
        self.table_widget = TranscriptionSegmentsEditorWidget(
            transcription_id=UUID(hex=self.transcription.id),
            translator=self.translator,
            parent=self
        )
        self.table_widget.segment_selected.connect(self.on_segment_selected)
        self.table_widget.timestamp_being_edited.connect(
            self.on_timestamp_being_edited)
        self.table_widget.speakers_changed.connect(self.on_speakers_changed)
        # Every edit in the table (text, timestamps, speakers, translations)
        # is saved to the database as it is made
        self.table_widget.model().dataChanged.connect(self._mark_modified)

    def _setup_speaker_filter(self):
        self.speaker_filter_frame = QFrame()
        self.speaker_filter_frame.setFrameStyle(QFrame.Shape.StyledPanel)
        self.speaker_filter_frame.setMaximumHeight(50)

        speaker_filter_layout = QHBoxLayout(self.speaker_filter_frame)
        speaker_filter_layout.setContentsMargins(10, 5, 10, 5)
        speaker_filter_layout.addWidget(QLabel(_("Speaker:")))

        self.speaker_filter_combo = QComboBox()
        self.speaker_filter_combo.setMinimumWidth(180)
        self.speaker_filter_combo.currentIndexChanged.connect(
            self._render_speakers_view
        )
        speaker_filter_layout.addWidget(self.speaker_filter_combo)
        speaker_filter_layout.addStretch()
        self.speaker_filter_frame.hide()
        self._refresh_speaker_filter()

    def _setup_media_players(self):
        self.text_display_box = TextDisplayBox(self)
        self.is_video = is_video_file(self.transcription.file) if self.transcription.file else False
        # A video plays in the video player, so this one need not decode the
        # audio a second time
        self.audio_player = AudioPlayer(
            file_path=self.transcription.file, decode_audio=not self.is_video)
        self.video_player = None

        self.media_player_stack = QStackedWidget()
        self.media_player_stack.addWidget(self.audio_player)

        # Audio only needs a compact controls row. Without an upper bound the
        # splitter can let it consume most of the viewer and squeeze the
        # transcript table down to a single row.
        if not self.is_video:
            self.media_player_stack.setMaximumHeight(
                self.AUDIO_PLAYER_MAX_HEIGHT
            )

        if self.is_video:
            self.video_player = VideoPlayer(file_path=self.transcription.file)
            self.media_player_stack.addWidget(self.video_player)

        self.current_media_player = None
        self.load_transcription_media()

        self.audio_player.position_ms_changed.connect(
            self.on_audio_player_position_ms_changed
        )
        if self.video_player:
            self.video_player.position_ms_changed.connect(
                self.on_audio_player_position_ms_changed
            )

        self.audio_player.playback_state_changed.connect(
            self.on_audio_playback_state_changed
        )
        if self.video_player:
            self.video_player.media_player.playbackStateChanged.connect(
                self.on_audio_playback_state_changed
            )

    def _setup_current_segment_frame(self):
        self.current_segment_frame = QFrame()
        self.current_segment_frame.setFrameStyle(QFrame.Shape.NoFrame)

        segment_layout = QVBoxLayout(self.current_segment_frame)
        segment_layout.setContentsMargins(4, 4, 4, 4)
        segment_layout.setSpacing(0)

        self.current_segment_text = QLabel("")
        self.current_segment_text.setAlignment(
            Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop)
        self.current_segment_text.setWordWrap(True)
        self.current_segment_text.setStyleSheet(
            "color: #666; line-height: 1.2; margin: 0; padding: 4px;")
        self.current_segment_text.setMinimumHeight(60)
        self.current_segment_text.setSizePolicy(
            QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Preferred)

        self.current_segment_scroll_area = QScrollArea()
        self.current_segment_scroll_area.setWidget(self.current_segment_text)
        self.current_segment_scroll_area.setWidgetResizable(True)
        self.current_segment_scroll_area.setFrameStyle(QFrame.Shape.NoFrame)
        self.current_segment_scroll_area.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.current_segment_scroll_area.setVerticalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.current_segment_scroll_area.setStyleSheet(
            "QScrollBar:vertical { width: 12px; } QScrollBar::handle:vertical { background: #ccc; border-radius: 6px; }")

        segment_layout.addWidget(self.current_segment_scroll_area)
        self.current_segment_frame.hide()

    def _setup_toolbar(self):
        toolbar = ToolBar(self)

        self.view_mode_tool_button = TranscriptionViewModeToolButton(
            self.shortcuts,
            self.has_translations,
            self.translator.translation,
            self.has_speakers,
        )
        self.view_mode_tool_button.view_mode_changed.connect(
            self.on_view_mode_changed)
        toolbar.addWidget(self.view_mode_tool_button)

        export_tool_button = QToolButton()
        export_tool_button.setText(_("Export"))
        export_tool_button.setIcon(FileDownloadIcon(self))
        export_tool_button.setToolButtonStyle(
            Qt.ToolButtonStyle.ToolButtonTextBesideIcon
        )
        export_tool_button.setMinimumWidth(100)

        export_transcription_menu = ExportTranscriptionMenu(
            self.transcription,
            self.transcription_service,
            self.has_translations,
            self.translator.translation,
            self
        )
        export_tool_button.setMenu(export_transcription_menu)
        export_tool_button.setPopupMode(
            QToolButton.ToolButtonPopupMode.MenuButtonPopup)
        export_tool_button.clicked.connect(export_tool_button.showMenu)
        toolbar.addWidget(export_tool_button)

        translate_button = QToolButton()
        translate_button.setText(_("Translate"))
        translate_button.setIcon(TranslateIcon(self))
        translate_button.setToolButtonStyle(
            Qt.ToolButtonStyle.ToolButtonTextBesideIcon
        )
        translate_button.clicked.connect(self.on_translate_button_clicked)
        toolbar.addWidget(translate_button)

        resize_button = QToolButton()
        resize_button.setText(_("Resize"))
        resize_button.setObjectName("resize_button")
        resize_button.setIcon(ResizeIcon(self))
        resize_button.setToolButtonStyle(
            Qt.ToolButtonStyle.ToolButtonTextBesideIcon
        )
        resize_button.clicked.connect(self.on_resize_button_clicked)
        toolbar.addWidget(resize_button)

        if not (platform.system() == "Darwin" and platform.machine() == "x86_64"):
            self.speaker_identification_button = QToolButton()
            self.speaker_identification_button.setText(_("Identify Speakers"))
            self.speaker_identification_button.setObjectName("speaker_identification_button")
            self.speaker_identification_button.setIcon(SpeakerIdentificationIcon(self))
            self.speaker_identification_button.setToolButtonStyle(
                Qt.ToolButtonStyle.ToolButtonTextBesideIcon
            )
            self.speaker_identification_button.clicked.connect(
                self.on_speaker_identification_button_clicked)
            toolbar.addWidget(self.speaker_identification_button)

        self.find_button = QToolButton()
        self.find_button.setText(_("Find"))
        self.find_button.setIcon(VisibilityIcon(self))
        self.find_button.setToolButtonStyle(
            Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.find_button.setToolTip(_("Show/Hide Search Bar (Ctrl+F)"))
        self.find_button.setCheckable(True)
        self.find_button.setChecked(False)
        self.find_button.clicked.connect(self.toggle_search_bar_visibility)
        toolbar.addWidget(self.find_button)

        layout = QVBoxLayout(self)
        layout.setMenuBar(toolbar)

    def _finalize_ui(self):
        self.create_search_bar()
        layout = self.layout()

        layout.addWidget(self.search_frame, 0)
        layout.addWidget(self.speaker_filter_frame, 0)

        self.media_splitter = QSplitter(Qt.Orientation.Vertical)
        self.media_splitter.setHandleWidth(8)
        self.media_splitter.addWidget(self.table_widget)
        self.media_splitter.addWidget(self.media_player_stack)
        self.media_splitter.setCollapsible(0, False)
        self.media_splitter.setCollapsible(1, False)
        self.media_splitter.setStretchFactor(0, 1)
        self.media_splitter.setStretchFactor(1, 0)
        self.media_splitter.splitterMoved.connect(self.on_splitter_moved)

        self.create_loop_controls()
        layout.addWidget(self.loop_controls_frame, 0)
        layout.addWidget(self.media_splitter, 1)
        layout.addWidget(self.text_display_box, 0)
        layout.addWidget(self.current_segment_frame, 1)

        self.current_segment_frame.hide()

        self.setLayout(layout)
        self.setup_shortcuts()
        self.restore_ui_state()
        self.load_geometry()
        self.reset_view()

    def load_transcription_media(self):
        if self.is_video and self.video_player:
            self.media_player_stack.setCurrentWidget(self.video_player)
            self.current_media_player = self.video_player
        else:
            self.media_player_stack.setCurrentWidget(self.audio_player)
            self.current_media_player = self.audio_player

        # Load splitter sizes after determining media type
        if hasattr(self, 'media_splitter'):
            self.load_splitter_sizes()

    def restore_ui_state(self):
        """Restore UI state from settings"""
        # Restore playback controls visibility
        if self.playback_controls_visible:
            self.show_loop_controls()

        # Restore find widget visibility
        if self.find_widget_visible:
            self.show_search_bar()

    def create_search_bar(self):
        """Create the search bar widget"""
        self.search_frame = QFrame()
        self.search_frame.setFrameStyle(QFrame.Shape.StyledPanel)
        self.search_frame.setMaximumHeight(60)

        search_layout = QHBoxLayout(self.search_frame)
        search_layout.setContentsMargins(10, 5, 10, 5)

        # Find label
        search_label = QLabel(_("Find:"))
        search_label.setStyleSheet("font-weight: bold;")
        search_layout.addWidget(search_label)

        # Find input - make it wider for better usability
        self.search_input = QLineEdit()
        self.search_input.setPlaceholderText(_("Enter text to find..."))
        self.search_input.textChanged.connect(self.on_search_text_changed)
        self.search_input.returnPressed.connect(self.search_next)
        self.search_input.setMinimumWidth(300)  # Increased from 200 to 300

        # Add keyboard shortcuts for search navigation
        self.search_input.installEventFilter(self)

        search_layout.addWidget(self.search_input)

        # Search buttons - make them consistent height and remove hardcoded font sizes
        self.search_prev_button = QPushButton("↑")
        self.search_prev_button.setToolTip(_("Previous match (Shift+Enter)"))
        self.search_prev_button.clicked.connect(self.search_previous)
        self.search_prev_button.setEnabled(False)
        self.search_prev_button.setMaximumWidth(40)
        self.search_prev_button.setMinimumHeight(
            30)  # Ensure consistent height
        search_layout.addWidget(self.search_prev_button)

        self.search_next_button = QPushButton("↓")
        self.search_next_button.setToolTip(_("Next match (Ctrl+Enter)"))
        self.search_next_button.clicked.connect(self.search_next)
        self.search_next_button.setEnabled(False)
        self.search_next_button.setMaximumWidth(40)
        self.search_next_button.setMinimumHeight(
            30)  # Ensure consistent height
        search_layout.addWidget(self.search_next_button)

        # Clear button - make it bigger to accommodate different language translations
        self.clear_search_button = QPushButton(_("Clear"))
        self.clear_search_button.clicked.connect(self.clear_search)
        self.clear_search_button.setMaximumWidth(80)  # Increased from 60 to 80
        self.clear_search_button.setMinimumHeight(
            30)  # Ensure consistent height
        search_layout.addWidget(self.clear_search_button)

        # Results label
        self.search_results_label = QLabel("")
        self.search_results_label.setStyleSheet("color: #666;")
        search_layout.addWidget(self.search_results_label)

        search_layout.addStretch()

        # Initially hide the search bar
        self.search_frame.hide()

    def create_loop_controls(self):
        """Create the loop controls widget"""
        self.loop_controls_frame = QFrame()
        self.loop_controls_frame.setFrameStyle(QFrame.Shape.StyledPanel)
        self.loop_controls_frame.setMaximumHeight(50)

        loop_layout = QHBoxLayout(self.loop_controls_frame)
        loop_layout.setContentsMargins(10, 5, 10, 5)
        # Add some spacing between elements for better visual separation
        loop_layout.setSpacing(8)
        # Loop controls label
        loop_label = QLabel(_("Playback Controls:"))
        loop_label.setStyleSheet("font-weight: bold;")
        loop_layout.addWidget(loop_label)

        # Loop toggle button
        self.loop_toggle = QCheckBox(_("Loop Segment"))
        self.loop_toggle.setChecked(self.segment_looping_enabled)
        self.loop_toggle.setToolTip(
            _("Enable/disable looping when clicking on transcript segments"))
        self.loop_toggle.toggled.connect(self.on_loop_toggle_changed)
        loop_layout.addWidget(self.loop_toggle)

        # Follow audio toggle button
        self.follow_audio_enabled = self.settings.settings.value(
            "transcription_viewer/follow_audio_enabled", False, type=bool)
        self.follow_audio_toggle = QCheckBox(_("Follow Audio"))
        self.follow_audio_toggle.setChecked(self.follow_audio_enabled)
        self.follow_audio_toggle.setToolTip(
            _("Enable/disable following the current audio position in the transcript. When enabled, automatically scrolls to current text."))
        self.follow_audio_toggle.toggled.connect(
            self.on_follow_audio_toggle_changed)
        loop_layout.addWidget(self.follow_audio_toggle)

        # Visual separator
        separator1 = QFrame()
        separator1.setFrameShape(QFrame.Shape.VLine)
        separator1.setFrameShadow(QFrame.Shadow.Sunken)
        separator1.setMaximumHeight(20)
        loop_layout.addWidget(separator1)

        # Speed controls
        speed_label = QLabel("Speed:")
        speed_label.setStyleSheet("font-weight: bold;")
        loop_layout.addWidget(speed_label)

        self.speed_combo = QComboBox()
        self.speed_combo.setEditable(True)
        self.speed_combo.addItems(
            ["0.5x", "0.75x", "1x", "1.25x", "1.5x", "2x"])
        self.speed_combo.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self.speed_combo.currentTextChanged.connect(self.on_speed_changed)
        self.speed_combo.setMaximumWidth(80)
        loop_layout.addWidget(self.speed_combo)

        self.speed_down_btn = QPushButton("-")
        self.speed_down_btn.setMaximumWidth(40)  # Match search button width
        self.speed_down_btn.setMinimumHeight(30)  # Match search button height
        self.speed_down_btn.clicked.connect(self.decrease_speed)
        loop_layout.addWidget(self.speed_down_btn)

        self.speed_up_btn = QPushButton("+")
        self.speed_up_btn.setMaximumWidth(40)  # Match speed down button width
        self.speed_up_btn.setMinimumHeight(30)  # Match search button height
        self.speed_up_btn.clicked.connect(self.increase_speed)
        loop_layout.addWidget(self.speed_up_btn)

        # Initialize speed control with current value from audio player
        self.initialize_speed_control()

        # Visual separator
        separator2 = QFrame()
        separator2.setFrameShape(QFrame.Shape.VLine)
        separator2.setFrameShadow(QFrame.Shadow.Sunken)
        separator2.setMaximumHeight(20)
        loop_layout.addWidget(separator2)

        # Scroll to current button
        self.scroll_to_current_button = QPushButton(_("Scroll to Current"))
        self.scroll_to_current_button.setIcon(ScrollToCurrentIcon(self))
        self.scroll_to_current_button.setToolTip(
            _("Scroll to the currently spoken text"))
        self.scroll_to_current_button.clicked.connect(
            self.on_scroll_to_current_button_clicked)
        self.scroll_to_current_button.setMinimumHeight(30)
        self.scroll_to_current_button.setStyleSheet(
            "QPushButton { padding: 4px 8px; }")  # Better padding
        loop_layout.addWidget(self.scroll_to_current_button)

        loop_layout.addStretch()

        # Initially hide the loop controls frame
        self.loop_controls_frame.hide()

    def show_loop_controls(self):
        """Show the loop controls when audio is playing"""
        self.loop_controls_frame.show()

        # Save the visibility state to settings
        self.playback_controls_visible = True
        self.settings.settings.setValue(
            "transcription_viewer/playback_controls_visible", self.playback_controls_visible)

    def hide_loop_controls(self):
        """Hide the loop controls when audio is not playing"""
        self.loop_controls_frame.hide()

        # Save the visibility state to settings
        self.playback_controls_visible = False
        self.settings.settings.setValue(
            "transcription_viewer/playback_controls_visible", self.playback_controls_visible)

    def toggle_playback_controls_visibility(self):
        """Toggle the visibility of playback controls manually"""
        if self.loop_controls_frame.isVisible():
            self.hide_loop_controls()
        else:
            self.show_loop_controls()

    def _decoded_samples(self):
        """The audio the media player decoded, or None if it has not (yet)."""
        if self.current_media_player is None or sip.isdeleted(self.current_media_player):
            return None
        return self.current_media_player.decoded_samples()

    def _decoding_audio(self):
        """The media player's loader while it decodes the audio, or None."""
        if self.current_media_player is None or sip.isdeleted(self.current_media_player):
            return None
        return self.current_media_player.audio_loader()

    def toggle_audio_playback(self):
        """Toggle audio playback (play/pause)"""
        # Asks the player rather than its QMediaPlayer, which is paused while
        # the audio plays through sounddevice
        if self.current_media_player is None:
            return
        if self.current_media_player.is_playing():
            self.current_media_player.pause()
        else:
            self.current_media_player.play()

    def replay_current_segment(self):
        """Rewind current segment to its start and play if not already playing"""
        if self.currently_selected_segment is None:
            return

        # Get the start time of the currently selected segment
        start_time = self.currently_selected_segment.value("start_time")

        # Set position to the start of the segment
        if self.current_media_player:
            self.current_media_player.set_position(start_time)

        # If audio is not playing, start playing
        if self.current_media_player and not self.current_media_player.is_playing():
            self.current_media_player.play()

    def decrease_segment_start(self):
        """Decrease the start time of the current segment by 0.5 seconds"""
        self._adjust_segment_timestamp("start_time", -500)

    def increase_segment_start(self):
        """Increase the start time of the current segment by 0.5 seconds"""
        self._adjust_segment_timestamp("start_time", 500)

    def decrease_segment_end(self):
        """Decrease the end time of the current segment by 0.5 seconds"""
        self._adjust_segment_timestamp("end_time", -500)

    def increase_segment_end(self):
        """Increase the end time of the current segment by 0.5 seconds"""
        self._adjust_segment_timestamp("end_time", 500)

    def _adjust_segment_timestamp(self, field: str, delta_ms: int):
        """Helper method to adjust a segment's timestamp"""
        if self.currently_selected_segment is None:
            return

        # Get current segment row and ID
        segment_id = self.currently_selected_segment.value("id")
        segments = self.table_widget.segments()
        current_row = -1
        for i, segment in enumerate(segments):
            if segment.value("id") == segment_id:
                current_row = i
                break

        if current_row == -1:
            return

        # Get FRESH current values from the model (not from cached segment)
        from buzz.widgets.transcription_viewer.transcription_segments_editor_widget import Column
        start_col = Column.START.value
        end_col = Column.END.value

        current_start_time = self.table_widget.model().record(
            current_row).value("start_time")
        current_end_time = self.table_widget.model().record(current_row).value("end_time")

        # Calculate new value based on CURRENT database value
        if field == "start_time":
            current_value = current_start_time
        else:
            current_value = current_end_time

        new_value = current_value + delta_ms

        if field == "start_time":
            # Ensure start time doesn't go below 0
            new_value = max(0, new_value)
            # Ensure start time is less than end time
            if new_value >= current_end_time:
                return

            # Check overlap with previous segment
            if current_row > 0:
                prev_segment = self.table_widget.model().record(current_row - 1)
                prev_end = prev_segment.value("end_time")
                if new_value < prev_end:
                    # Ensure previous segment still ends after it starts
                    if new_value <= prev_segment.value("start_time"):
                        return

                    # Update previous segment's end time
                    self.table_widget.model().setData(
                        self.table_widget.model().index(current_row - 1, end_col),
                        new_value
                    )
        else:  # end_time
            # Ensure end time is greater than start time
            if new_value <= current_start_time:
                return

            # Check overlap with next segment
            if current_row < len(segments) - 1:
                next_segment = self.table_widget.model().record(current_row + 1)
                next_start = next_segment.value("start_time")
                if new_value > next_start:
                    # Ensure next segment still starts before it ends
                    if new_value >= next_segment.value("end_time"):
                        return

                    # Update next segment's start time
                    self.table_widget.model().setData(
                        self.table_widget.model().index(current_row + 1, start_col),
                        new_value
                    )

        # Update the timestamp
        column = start_col if field == "start_time" else end_col
        self.table_widget.model().setData(
            self.table_widget.model().index(current_row, column),
            new_value
        )

        # Refresh the currently_selected_segment reference with fresh data from model
        self.currently_selected_segment = self.table_widget.model().record(current_row)

        # Update loop range if looping is enabled
        if self.segment_looping_enabled:
            updated_start = self.currently_selected_segment.value("start_time")
            updated_end = self.currently_selected_segment.value("end_time")

            if self.current_media_player:
                self.current_media_player.set_range(
                    (updated_start, updated_end))

    def on_audio_playback_state_changed(self, state):
        """Handle audio playback state changes to automatically show playback controls"""
        from PyQt6.QtMultimedia import QMediaPlayer

        if state == QMediaPlayer.PlaybackState.PlayingState:
            # Show playback controls when audio starts playing
            if self.view_mode == ViewMode.TIMESTAMPS:
                self.show_loop_controls()

    def initialize_speed_control(self):
        rate = self.settings.value(self.settings.Key.AUDIO_PLAYBACK_RATE, 1.0, float)
        self.set_speed(rate)

    def on_speed_changed(self, speed_text: str):
        """Handle speed change from the combo box"""
        try:
            # Extract the numeric value from speed text (e.g., "1.5x" -> 1.5)
            clean_text = speed_text.replace('x', '').strip()
            speed_value = float(clean_text)

            # Clamp the speed value to valid range
            speed_value = max(0.1, min(5.0, speed_value))

            # Update the combo box text to show the clamped value
            if not speed_text.endswith('x'):
                speed_text = f"{speed_value:.2f}x"

            # Block signals to prevent recursion
            self.speed_combo.blockSignals(True)
            self.speed_combo.setCurrentText(speed_text)
            self.speed_combo.blockSignals(False)

            # Set the playback rate on the audio player
            if self.current_media_player:
                self.current_media_player.set_playback_rate(speed_value)
            # Save the new rate to settings
            self.settings.set_value(
                self.settings.Key.AUDIO_PLAYBACK_RATE, speed_value)
        except ValueError:
            logging.warning(f"Invalid speed value: {speed_text}")
            # Reset to current valid value
            current_text = self.speed_combo.currentText()
            if current_text != speed_text:
                self.speed_combo.setCurrentText(current_text)

    def increase_speed(self):
        """Increase speed by 0.05"""
        current_speed = self.get_current_speed()
        new_speed = min(5.0, current_speed + 0.05)
        self.set_speed(new_speed)

    def decrease_speed(self):
        """Decrease speed by 0.05"""
        current_speed = self.get_current_speed()
        new_speed = max(0.1, current_speed - 0.05)
        self.set_speed(new_speed)

    def get_current_speed(self) -> float:
        """Get the current playback speed as a float"""
        try:
            speed_text = self.speed_combo.currentText()
            return float(speed_text.replace('x', ''))
        except ValueError:
            return 1.0

    def set_speed(self, speed: float):
        """Set the playback speed programmatically"""
        speed = max(0.1, min(5.0, speed))
        self.on_speed_changed(f"{speed:.2f}x")

    def on_search_text_changed(self, text: str):
        """Handle search text changes"""
        self.search_text = text.strip()
        if self.search_text:
            # Debounce search to avoid UI jumping while typing
            if len(self.search_text) >= 2:
                self.search_debounce_timer.start(300)  # 300ms delay
            self.search_frame.show()
        else:
            self.search_debounce_timer.stop()
            self.clear_search()
            # Don't hide the search frame immediately, let user clear it manually

    def perform_search(self):
        """Perform the actual search based on current view mode"""
        self.search_results = []
        self.current_search_index = 0

        if self.view_mode == ViewMode.TIMESTAMPS:
            self.search_in_table()
        else:  # TEXT or TRANSLATION mode
            self.search_in_text()

        self.update_search_ui()

    def search_in_table(self):
        """Search in the table view (segments)"""
        segments = self.table_widget.segments()
        search_text_lower = normalize("NFC", self.search_text).lower()

        # Limit search results to avoid performance issues with very long segments
        max_results = 100

        for i, segment in enumerate(segments):
            if len(self.search_results) >= max_results:
                break

            text = normalize("NFC", segment.value("text")).lower()
            speaker = normalize("NFC", segment.value("speaker") or "").lower()
            if search_text_lower in text or search_text_lower in speaker:
                self.search_results.append(("table", i, segment))

        # Also search in translations if available
        if self.has_translations:
            for i, segment in enumerate(segments):
                if len(self.search_results) >= max_results:
                    break

                translation = normalize("NFC", segment.value("translation")).lower()
                if search_text_lower in translation:
                    self.search_results.append(("table", i, segment))

    def search_in_text(self):
        """Search in the text display box"""
        document = self.text_display_box.document()
        query = _document_query(self.search_text)

        # Limit search results to avoid performance issues with very long text
        max_results = 100

        start = 0
        while len(self.search_results) < max_results:
            match = document.find(query, start)
            if match.isNull():
                break
            # Keep Qt's UTF-16 offsets for both ends of the selection.
            self.search_results.append(
                ("text", match.selectionStart(), match.selectionEnd())
            )
            start = match.selectionStart() + 1  # Include overlapping matches.

    def update_search_ui(self):
        """Update the search UI elements"""
        if self.search_results:
            # Show "1 of X matches" format for consistency with navigation
            if len(self.search_results) >= 100:
                self.search_results_label.setText(_("1 of 100+ matches"))
            else:
                self.search_results_label.setText(
                    _("1 of ") + str(len(self.search_results)) + _(" matches"))
            self.search_prev_button.setEnabled(True)
            self.search_next_button.setEnabled(True)
            self.highlight_current_match()
        else:
            self.search_results_label.setText(_("No matches found"))
            self.search_prev_button.setEnabled(False)
            self.search_next_button.setEnabled(False)

    def highlight_current_match(self):
        """Highlight the current search match"""
        if not self.search_results:
            return

        match_type, match_data, match_end = self.search_results[self.current_search_index]

        if match_type == "table":
            # Highlight in table
            self.highlight_table_match(match_data)
        else:  # text
            # Highlight in text display
            self.highlight_text_match(match_data, match_end)

    def highlight_table_match(self, row_index: int):
        """Highlight a match in the table view"""
        # Select the row containing the match
        self.table_widget.selectRow(row_index)
        # Scroll to the row
        self.table_widget.scrollTo(
            self.table_widget.model().index(row_index, 0))

    def highlight_text_match(self, start_pos: int, end_pos: int):
        """Highlight a match in the text display"""
        cursor = QTextCursor(self.text_display_box.document())
        cursor.setPosition(start_pos)
        cursor.setPosition(end_pos, QTextCursor.MoveMode.KeepAnchor)
        # Set the cursor to highlight the text
        self.text_display_box.setTextCursor(cursor)

        # Ensure the highlighted text is visible
        self.text_display_box.ensureCursorVisible()

    def search_next(self):
        """Go to next search result"""
        if not self.search_results:
            return

        self.current_search_index = (
            self.current_search_index + 1) % len(self.search_results)
        self.highlight_current_match()
        self.update_search_results_label()

    def search_previous(self):
        """Go to previous search result"""
        if not self.search_results:
            return

        self.current_search_index = (
            self.current_search_index - 1) % len(self.search_results)
        self.highlight_current_match()
        self.update_search_results_label()

    def search_next_if_results(self):
        """Go to next search result only if there are results (for global shortcut)"""
        if self.search_results:
            self.search_next()

    def search_previous_if_results(self):
        """Go to previous search result only if there are results (for global shortcut)"""
        if self.search_results:
            self.search_previous()

    def update_search_results_label(self):
        """Update the search results label with current position"""
        if self.search_results:
            if len(self.search_results) >= 100:
                self.search_results_label.setText(
                    str(self.current_search_index + 1) + _(" of 100+ matches"))
            else:
                self.search_results_label.setText(str(
                    self.current_search_index + 1) + _(" of ") + str(len(self.search_results)) + _(" matches"))

    def clear_search(self):
        """Clear the search and reset highlighting"""
        self.search_text = ""
        self.search_results = []
        self.current_search_index = 0
        self.search_input.clear()
        self.search_results_label.setText("")

        self.search_prev_button.setEnabled(False)
        self.search_next_button.setEnabled(False)

        # Clear text highlighting
        if self.view_mode in (
            ViewMode.TEXT,
            ViewMode.TRANSLATION,
            ViewMode.SPEAKERS,
        ):
            cursor = QTextCursor(self.text_display_box.document())
            cursor.clearSelection()
            self.text_display_box.setTextCursor(cursor)

        # Keep search bar visible but clear the input
        self.search_input.setFocus()

    def hide_search_bar(self):
        """Hide the search bar completely"""
        self.search_frame.hide()
        self.find_button.setChecked(False)  # Sync button state
        self.clear_search()
        self.search_input.clearFocus()

        # Save the visibility state to settings
        self.find_widget_visible = False
        self.settings.settings.setValue(
            "transcription_viewer/find_widget_visible", False)

    def setup_shortcuts(self):
        """Set up keyboard shortcuts"""
        from PyQt6.QtGui import QShortcut, QKeySequence

        # Search shortcut (Ctrl+F)
        search_shortcut = QShortcut(QKeySequence(
            self.shortcuts.get(Shortcut.SEARCH_TRANSCRIPT)), self)
        search_shortcut.activated.connect(self.focus_search_input)

        # Search navigation shortcuts (Ctrl+Enter / Shift+Enter)
        search_next_shortcut = QShortcut(QKeySequence(
            self.shortcuts.get(Shortcut.SEARCH_NEXT)), self)
        search_next_shortcut.activated.connect(self.search_next_if_results)

        search_prev_shortcut = QShortcut(QKeySequence(
            self.shortcuts.get(Shortcut.SEARCH_PREVIOUS)), self)
        search_prev_shortcut.activated.connect(self.search_previous_if_results)

        # Scroll to current text shortcut (Ctrl+G)
        scroll_to_current_shortcut = QShortcut(QKeySequence(
            self.shortcuts.get(Shortcut.SCROLL_TO_CURRENT_TEXT)), self)
        scroll_to_current_shortcut.activated.connect(
            self.on_scroll_to_current_button_clicked)

        # Play/Pause audio shortcut (Ctrl+P)
        play_pause_shortcut = QShortcut(QKeySequence(
            self.shortcuts.get(Shortcut.PLAY_PAUSE_AUDIO)), self)
        play_pause_shortcut.activated.connect(self.toggle_audio_playback)

        # Replay current segment shortcut (Ctrl+Shift+P)
        replay_segment_shortcut = QShortcut(QKeySequence(
            self.shortcuts.get(Shortcut.REPLAY_CURRENT_SEGMENT)), self)
        replay_segment_shortcut.activated.connect(self.replay_current_segment)

        # Playback controls visibility shortcut (Ctrl+Alt+P)
        playback_controls_shortcut = QShortcut(QKeySequence(
            self.shortcuts.get(Shortcut.TOGGLE_PLAYBACK_CONTROLS)), self)
        playback_controls_shortcut.activated.connect(
            self.toggle_playback_controls_visibility)

        # Segment timestamp adjustment shortcuts
        decrease_start_shortcut = QShortcut(QKeySequence(
            self.shortcuts.get(Shortcut.DECREASE_SEGMENT_START)), self)
        decrease_start_shortcut.activated.connect(self.decrease_segment_start)

        increase_start_shortcut = QShortcut(QKeySequence(
            self.shortcuts.get(Shortcut.INCREASE_SEGMENT_START)), self)
        increase_start_shortcut.activated.connect(self.increase_segment_start)

        decrease_end_shortcut = QShortcut(QKeySequence(
            self.shortcuts.get(Shortcut.DECREASE_SEGMENT_END)), self)
        decrease_end_shortcut.activated.connect(self.decrease_segment_end)

        increase_end_shortcut = QShortcut(QKeySequence(
            self.shortcuts.get(Shortcut.INCREASE_SEGMENT_END)), self)
        increase_end_shortcut.activated.connect(self.increase_segment_end)

    def focus_search_input(self):
        """Toggle the search bar visibility and focus the input field"""
        if self.search_frame.isVisible():
            self.hide_search_bar()
        else:
            self.search_frame.show()
            self.find_button.setChecked(True)  # Sync button state
            self.search_input.setFocus()
            self.search_input.selectAll()

            # Save the visibility state to settings
            self.find_widget_visible = True
            self.settings.settings.setValue(
                "transcription_viewer/find_widget_visible", True)

    def toggle_search_bar_visibility(self):
        """Toggle the search bar visibility"""
        if self.search_frame.isVisible():
            self.hide_search_bar()
        else:
            self.show_search_bar()

        # Save the visibility state to settings
        self.find_widget_visible = self.search_frame.isVisible()
        self.settings.settings.setValue(
            "transcription_viewer/find_widget_visible", self.find_widget_visible)

    def show_search_bar(self):
        """Show the search bar and focus the input"""
        self.search_frame.show()
        self.find_button.setChecked(True)
        self.search_input.setFocus()
        self.search_input.selectAll()

        # Save the visibility state to settings
        self.find_widget_visible = True
        self.settings.settings.setValue(
            "transcription_viewer/find_widget_visible", True)

    def eventFilter(self, obj, event):
        """Event filter to handle keyboard shortcuts in search input"""
        from PyQt6.QtCore import QEvent, Qt

        if obj == self.search_input and event.type() == QEvent.Type.KeyPress:
            # The event is already a QKeyEvent, no need to create a new one
            if event.key() == Qt.Key.Key_Return and event.modifiers() == Qt.KeyboardModifier.ShiftModifier:
                self.search_previous()
                return True
            elif event.key() == Qt.Key.Key_Escape:
                self.hide_search_bar()
                return True
        return super().eventFilter(obj, event)

    def _refresh_speaker_filter(self):
        if not hasattr(self, "speaker_filter_combo"):
            return

        previous_filter = (
            self.speaker_filter_combo.currentData()
            if self.speaker_filter_combo.count()
            else None
        )
        segments = self.transcription_service.get_transcription_segments(
            transcription_id=self.transcription.id_as_uuid
        )
        speakers = []
        has_unassigned = False
        for segment in segments:
            speaker = segment.speaker.strip()
            if speaker:
                if speaker not in speakers:
                    speakers.append(speaker)
            else:
                has_unassigned = True

        self.speaker_filter_combo.blockSignals(True)
        self.speaker_filter_combo.clear()
        self.speaker_filter_combo.addItem(_("All speakers"), None)
        for speaker in speakers:
            self.speaker_filter_combo.addItem(speaker, speaker)
        if has_unassigned:
            self.speaker_filter_combo.addItem(_("Unassigned"), "")

        previous_index = self.speaker_filter_combo.findData(previous_filter)
        self.speaker_filter_combo.setCurrentIndex(max(previous_index, 0))
        self.speaker_filter_combo.blockSignals(False)

    def _segment_separator(self) -> str:
        return segment_separator(
            self.transcription.language,
            self.transcription.task,
            self.transcription.word_level_timings,
            self.transcription.id,
        )

    def _render_speakers_view(self, _index=None):
        if not hasattr(self, "text_display_box"):
            return

        segments = self.transcription_service.get_transcription_segments(
            transcription_id=self.transcription.id_as_uuid
        )
        selected_speaker = (
            self.speaker_filter_combo.currentData()
            if hasattr(self, "speaker_filter_combo")
            else None
        )

        paragraph_split_time = int(
            os.getenv("BUZZ_PARAGRAPH_SPLIT_TIME", "2000")
        )
        groups, speaker_order = group_speaker_segments(
            segments,
            paragraph_split_time=paragraph_split_time,
            separator=self._segment_separator(),
        )

        colors = {
            speaker: QColor(SPEAKER_COLORS[index % len(SPEAKER_COLORS)])
            for index, speaker in enumerate(speaker_order)
        }
        default_text_color = self.text_display_box.palette().color(
            QPalette.ColorRole.Text
        )

        self.text_display_box.clear()
        cursor = self.text_display_box.textCursor()
        cursor.movePosition(QTextCursor.MoveOperation.Start)
        rendered_group_count = 0

        for group in groups:
            speaker = group.speaker
            if selected_speaker is not None and speaker != selected_speaker:
                continue

            speaker_label = speaker or _("Unassigned")
            label_format = QTextCharFormat()
            label_format.setFontWeight(QFont.Weight.Bold)
            label_format.setForeground(
                colors.get(speaker, QColor("#757575"))
            )
            cursor.insertText(f"● {speaker_label}\n", label_format)

            body_format = QTextCharFormat()
            body_format.setForeground(default_text_color)
            cursor.insertText(group.text + "\n\n", body_format)
            rendered_group_count += 1

        if rendered_group_count == 0:
            empty_format = QTextCharFormat()
            empty_format.setForeground(default_text_color)
            cursor.insertText(_("No segments for this speaker."), empty_format)

        cursor.movePosition(QTextCursor.MoveOperation.Start)
        self.text_display_box.setTextCursor(cursor)

    def on_speakers_changed(self, speakers: list[str]):
        self.has_speakers = bool(speakers)
        if hasattr(self, "view_mode_tool_button"):
            self.view_mode_tool_button.on_speakers_changed(speakers)
        self._refresh_speaker_filter()

        if self.view_mode == ViewMode.SPEAKERS:
            if not self.has_speakers:
                self.view_mode = ViewMode.TIMESTAMPS
                self.reset_view()
            else:
                self._render_speakers_view()

    def _set_plain_text_display(self, text: str):
        """Replace rich speaker styling with the normal text-view format."""
        self.text_display_box.setPlainText(text)

        plain_format = QTextCharFormat()
        plain_format.setFontWeight(QFont.Weight.Normal)
        plain_format.setForeground(
            self.text_display_box.palette().color(QPalette.ColorRole.Text)
        )

        cursor = QTextCursor(self.text_display_box.document())
        cursor.select(QTextCursor.SelectionType.Document)
        cursor.setCharFormat(plain_format)
        cursor.clearSelection()
        cursor.movePosition(QTextCursor.MoveOperation.Start)
        self.text_display_box.setTextCursor(cursor)
        self.text_display_box.setCurrentCharFormat(plain_format)

    def reset_view(self):
        if hasattr(self, 'media_splitter'):
            self.load_splitter_sizes()

        if self.view_mode == ViewMode.TIMESTAMPS:
            self.speaker_filter_frame.hide()
            self.text_display_box.hide()
            self.table_widget.show()
            self.media_splitter.show()
            if self.current_media_player:
                self.current_media_player.show()
            # Show playback controls in timestamps mode
            if self.playback_controls_visible:
                self.loop_controls_frame.show()
        elif self.view_mode == ViewMode.TEXT:
            self.speaker_filter_frame.hide()
            segments = self.transcription_service.get_transcription_segments(
                transcription_id=self.transcription.id_as_uuid
            )

            combined_text = ""
            previous_end_time = None
            # Speaker labels need the space whatever the language
            separator = (
                " "
                if any(segment.speaker.strip() for segment in segments)
                else self._segment_separator()
            )

            paragraph_split_time = int(
                os.getenv("BUZZ_PARAGRAPH_SPLIT_TIME", "2000"))

            for segment in segments:
                if previous_end_time is not None and (segment.start_time - previous_end_time) >= paragraph_split_time:
                    combined_text += "\n\n"
                text = strip_segment_text(segment.text, separator)
                if segment.speaker.strip():
                    text = f"{segment.speaker.strip()}: {text}"
                combined_text += text + separator
                previous_end_time = segment.end_time

            self._set_plain_text_display(combined_text.strip())
            self.text_display_box.show()
            self.table_widget.hide()
            self.media_splitter.hide()
            if self.current_media_player:
                self.current_media_player.hide()
            # Hide playback controls in text mode
            self.loop_controls_frame.hide()
            # Hide current segment display in text mode
            self.current_segment_frame.hide()
        elif self.view_mode == ViewMode.SPEAKERS:
            self.speaker_filter_frame.show()
            self._refresh_speaker_filter()
            self._render_speakers_view()
            self.text_display_box.show()
            self.table_widget.hide()
            self.media_splitter.hide()
            if self.current_media_player:
                self.current_media_player.hide()
            self.loop_controls_frame.hide()
            self.current_segment_frame.hide()
        else:  # ViewMode.TRANSLATION
            self.speaker_filter_frame.hide()
            segments = self.transcription_service.get_transcription_segments(
                transcription_id=self.transcription.id_as_uuid
            )
            self._set_plain_text_display(
                " ".join(
                    (
                        f"{segment.speaker.strip()}: {segment.translation.strip()}"
                        if segment.speaker.strip()
                        else segment.translation.strip()
                    )
                    for segment in segments
                )
            )
            self.text_display_box.show()
            self.table_widget.hide()
            self.media_splitter.hide()
            if self.current_media_player:
                self.current_media_player.hide()
            # Hide playback controls in translation mode
            self.loop_controls_frame.hide()
            # Hide current segment display in translation mode
            self.current_segment_frame.hide()

        # Refresh search if there's active search text
        if self.search_text:
            self.perform_search()

    def on_view_mode_changed(self, view_mode: ViewMode) -> None:
        if view_mode == ViewMode.SPEAKERS and not self.has_speakers:
            return
        self.view_mode = view_mode
        self.reset_view()

        # Refresh search if there's active search text
        if self.search_text:
            self.perform_search()

    def on_segment_selected(self, segment: QSqlRecord):
        # Store the currently selected segment for loop functionality
        self.currently_selected_segment = segment

        # Show the current segment frame and update the text
        self.current_segment_frame.show()
        segment_text = segment.value("text")
        speaker = (segment.value("speaker") or "").strip()
        if speaker:
            segment_text = f"{speaker}: {segment_text}"
        self.current_segment_text.setText(segment_text)

        # Force the text label to recalculate its size
        self.current_segment_text.adjustSize()

        # Resize the frame to fit the text content
        self.resize_current_segment_frame()

        # Ensure the scroll area updates properly and shows scrollbars when needed
        self.current_segment_scroll_area.updateGeometry()
        self.current_segment_scroll_area.verticalScrollBar(
        ).setVisible(True)  # Ensure scrollbar is visible

        start_time_ms = segment.value("start_time")
        end_time_ms = segment.value("end_time")

        if not self.current_media_player:
            return

        if self.current_media_player.position_ms < start_time_ms or self.current_media_player.position_ms > end_time_ms:
            self.current_media_player.set_position(start_time_ms)

        if self.segment_looping_enabled:
            self.current_media_player.set_range((start_time_ms, end_time_ms))

            # Reset looping flag to ensure new loops work
            self.current_media_player.is_looping = False
        else:
            row = self.table_widget.find_segment_row_by_id(segment.value("id"))
            if row != -1:
                self.table_widget.highlight_and_scroll_to_row(row)

    def on_timestamp_being_edited(self, row: int, column: int, new_value_ms: int):
        """Handle real-time timestamp editing to update loop range immediately"""
        # Only update if looping is enabled and we're editing the currently selected segment
        if not self.segment_looping_enabled or self.currently_selected_segment is None:
            return

        # Check if we're editing the currently selected segment
        segments = self.table_widget.segments()
        if row >= len(segments):
            return

        edited_segment = segments[row]
        if edited_segment.value("id") != self.currently_selected_segment.value("id"):
            return

        # Import Column enum to check which column is being edited
        from buzz.widgets.transcription_viewer.transcription_segments_editor_widget import Column

        # Update the loop range based on which timestamp is being edited
        if column == Column.START.value:
            # Editing start time - update loop start
            end_time = edited_segment.value("end_time")
            self.audio_player.set_range((new_value_ms, end_time))
        elif column == Column.END.value:
            # Editing end time - update loop end
            start_time = edited_segment.value("start_time")
            self.audio_player.set_range((start_time, new_value_ms))

    def on_audio_player_position_ms_changed(self, position_ms: int) -> None:
        current_segment_index = self.table_widget.find_segment_index_at(position_ms)
        if current_segment_index == -1:
            return

        current_segment = self.table_widget.segments()[current_segment_index]
        current_text = current_segment.value("text")

        # Only update UI if the displayed text actually changed
        if self.current_segment_text.text() != current_text:
            self.current_segment_text.setText(current_text)
            self.current_segment_frame.show()
            self.current_segment_text.adjustSize()
            self.resize_current_segment_frame()
            self.current_segment_scroll_area.updateGeometry()
            self.current_segment_scroll_area.verticalScrollBar().setVisible(True)

        if self.follow_audio_enabled:
            if not self.segment_looping_enabled or self.currently_selected_segment is None:
                self.table_widget.highlight_and_scroll_to_row(current_segment_index)
            else:
                if current_segment.value("id") != self.currently_selected_segment.value("id"):
                    self.table_widget.highlight_and_scroll_to_row(current_segment_index)
        else:
            if self.currently_selected_segment is not None:
                selected_row = self.table_widget.find_segment_row_by_id(
                    self.currently_selected_segment.value("id"))
                if selected_row != -1:
                    self.table_widget.highlight_and_scroll_to_row(selected_row)

    def resize_current_segment_frame(self):
        """
        Resize the current segment frame to fit its content, using the actual rendered size
        of the text label (including line wrapping). This ensures the frame is tall enough
        for the visible text, up to a reasonable maximum.
        """
        text = self.current_segment_text.text()
        if not text:
            self.current_segment_frame.setMaximumHeight(0)
            self.current_segment_frame.setMinimumHeight(0)
            return

        # Calculate the height needed for the text area
        line_height = self.current_segment_text.fontMetrics().lineSpacing()
        max_visible_lines = 3  # Fixed at 3 lines for consistency and clean UI

        # Calculate the height needed for the maximum visible lines (25% larger)
        text_height = line_height * max_visible_lines * 1.25

        # Add some vertical margins/padding
        margins = 8  # Increased from 2 to 8 for better spacing

        # Calculate total height needed (no header height anymore)
        total_height = text_height + margins

        # Convert to integer since Qt methods expect int values
        total_height = int(total_height)

        # Set maximum height to ensure consistent sizing, but allow minimum to be flexible
        self.current_segment_frame.setMaximumHeight(total_height)
        self.current_segment_frame.setMinimumHeight(total_height)

        # Convert text_height to integer since Qt methods expect int values
        text_height = int(text_height)

        # Allow the scroll area to be flexible in height for proper scrolling
        self.current_segment_scroll_area.setMinimumHeight(text_height)
        self.current_segment_scroll_area.setMaximumHeight(text_height)

        # Allow the text label to size naturally for proper scrolling
        self.current_segment_text.setMinimumHeight(text_height)

    def load_preferences(self):
        self.settings.settings.beginGroup("file_transcriber")
        preferences = FileTranscriptionPreferences.load(
            settings=self.settings.settings)
        self.settings.settings.endGroup()
        return preferences

    def save_preferences(self):
        preferences = FileTranscriptionPreferences.from_transcription_options(
            transcription_options=self.transcription_options,
            file_transcription_options=self.file_transcription_options,
        )
        self.settings.settings.beginGroup("file_transcriber")
        preferences.save(settings=self.settings.settings)
        self.settings.settings.endGroup()

    def open_advanced_settings(self):
        self.transcription_options_dialog.show()

    def on_transcription_options_changed(
            self, transcription_options: TranscriptionOptions
    ):
        self.transcription_options = transcription_options

    def has_translation_settings(self) -> bool:
        return bool(
            self.transcription_options.llm_model
            and self.transcription_options.llm_prompt
        )

    def on_translate_button_clicked(self):
        if len(self.openai_access_token) == 0:
            QMessageBox.information(
                self,
                _("API Key Required"),
                _("Please enter OpenAI API Key in preferences")
            )

            return

        # Always let the user review the AI model and instructions before
        # translating, translation starts when the settings are accepted.
        self.translation_requested = True
        self.transcription_options_dialog.show()
        self.transcription_options_dialog.raise_()
        self.transcription_options_dialog.activateWindow()

    def on_translation_settings_accepted(self):
        if not self.translation_requested:
            return

        self.translation_requested = False
        self.run_translation()

    def on_translation_settings_rejected(self):
        self.translation_requested = False

    def run_translation(self):
        if not self.has_translation_settings():
            logging.warning(
                "Translation not started, AI model or instructions for AI are not set")
            return

        self.save_preferences()

        # Segments without text have nothing to translate
        segments = [
            segment for segment in self.table_widget.segments()
            if segment.value("text").strip()
        ]
        self.queued_translations += len(segments)
        logging.debug(
            f"Queueing {len(segments)} segments for translation "
            f"with model {self.transcription_options.llm_model}")
        for segment in segments:
            self.translator.enqueue(segment.value("text"), segment.value("id"))

    def on_translation_received(self, translation: str, _segment_id: int):
        self.received_translations += 1
        # The translator reports a failed translation as an empty one
        if not translation.strip():
            self.failed_translations += 1

        if self.received_translations < self.queued_translations:
            return

        failed, total = self.failed_translations, self.queued_translations
        self.queued_translations = 0
        self.received_translations = 0
        self.failed_translations = 0

        # The last results can still arrive after the window was closed
        if failed and not self._viewer_closed_emitted:
            self._show_failed_translations(failed, total)

    def _show_failed_translations(self, failed: int, total: int):
        message_box = QMessageBox(self)
        message_box.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        message_box.setIcon(QMessageBox.Icon.Warning)
        message_box.setWindowTitle(_("Translation incomplete"))
        message_box.setText(
            _("Segments that could not be translated: {} of {}. "
              "Their existing translations were not changed.").format(failed, total)
        )
        message_box.addButton(_("Ok"), QMessageBox.ButtonRole.AcceptRole)
        # Doesn't block, so the viewer stays usable
        message_box.open()

    def on_resize_button_clicked(self):
        self.transcription_resizer_dialog = TranscriptionResizerWidget(
            transcription=self.transcription,
            transcription_service=self.transcription_service,
            transcriptions_updated_signal=self.transcriptions_updated_signal,
        )

        # Not transcriptions_updated_signal, which all open viewers share, or
        # saving in another viewer would close this one too
        self.transcription_resizer_dialog.transcriptions_updated.connect(
            self._on_dialog_saved
        )

        self.transcription_resizer_dialog.show()

    def _activate_existing_dialog(self, dialog: QWidget):
        """Restore minimized window, bring to foreground, activate, and beep."""
        QApplication.beep()
        if dialog.isMinimized():
            dialog.setWindowState(dialog.windowState() & ~Qt.WindowState.WindowMinimized | Qt.WindowState.WindowActive)
        dialog.show()
        dialog.raise_()
        dialog.activateWindow()

    def on_speaker_identification_button_clicked(self):
        # Underlying libs do not support intel Macs
        if not (platform.system() == "Darwin" and platform.machine() == "x86_64"):
            running_instance = SpeakerIdentificationWidget.get_active_running_instance()
            if (
                running_instance is not None
                and running_instance is not self.speaker_identification_dialog
            ):
                self._activate_existing_dialog(running_instance)
                return

            if (
                self.speaker_identification_dialog is not None
                and not sip.isdeleted(self.speaker_identification_dialog)
                and self.speaker_identification_dialog.isVisible()
            ):
                self._activate_existing_dialog(self.speaker_identification_dialog)
                return

            self.speaker_identification_dialog = SpeakerIdentificationWidget(
                transcription=self.transcription,
                transcription_service=self.transcription_service,
                transcriptions_updated_signal=self.transcriptions_updated_signal,
                decoded_samples=self._decoded_samples,
                decoding_audio=self._decoding_audio,
            )

            self.speaker_identification_dialog.identification_started.connect(
                self._update_speaker_identification_button_state
            )
            self.speaker_identification_dialog.identification_finished_signal.connect(
                self._update_speaker_identification_button_state
            )

            self.speaker_identification_dialog.transcriptions_updated.connect(
                self._on_dialog_saved
            )

            self.speaker_identification_dialog.show()
            self._update_speaker_identification_button_state()

        pass

    def _setup_speaker_identification_monitoring(self):
        self._update_speaker_identification_button_state()

    def _update_speaker_identification_button_state(self):
        if self.speaker_identification_button is None:
            return
        running_instance = SpeakerIdentificationWidget.get_active_running_instance()
        is_another_running = (
            running_instance is not None
            and running_instance is not self.speaker_identification_dialog
        )
        self.speaker_identification_button.setEnabled(not is_another_running)
        if is_another_running:
            self.speaker_identification_button.setToolTip(
                _("Speaker identification is already in progress in another window")
            )
        else:
            self.speaker_identification_button.setToolTip("")

    def on_loop_toggle_changed(self, enabled: bool):
        """Handle loop toggle state change"""
        self.segment_looping_enabled = enabled
        # Save preference to settings
        self.settings.settings.setValue(
            "transcription_viewer/segment_looping_enabled", enabled)
        if enabled:
            # If looping is re-enabled,and we have a selected segment, return to it
            if self.currently_selected_segment is not None:
                # Find the row index of the selected segment
                segments = self.table_widget.segments()
                for i, segment in enumerate(segments):
                    if segment.value("id") == self.currently_selected_segment.value("id"):
                        # Highlight and scroll to the selected segment
                        self.table_widget.highlight_and_scroll_to_row(i)

                        start_time_ms = self.currently_selected_segment.value(
                            "start_time")
                        end_time_ms = self.currently_selected_segment.value(
                            "end_time")
                        # Set the loop range for the selected segment
                        if self.current_media_player:
                            self.current_media_player.set_range(
                                (start_time_ms, end_time_ms))

                            # If audio is currently playing and outside the range, jump to the start
                            current_pos = self.current_media_player.position_ms
                            if (self.current_media_player.is_playing() and
                                    (current_pos < start_time_ms or current_pos > end_time_ms)):
                                self.current_media_player.set_position(
                                    start_time_ms)

                                break
        else:
            # Clear any existing range if looping is disabled
            if self.current_media_player:
                self.current_media_player.clear_range()

    def on_follow_audio_toggle_changed(self, enabled: bool):
        """Handle follow audio toggle state change"""
        self.follow_audio_enabled = enabled
        # Save preference to settings
        self.settings.settings.setValue(
            "transcription_viewer/follow_audio_enabled", enabled)
        if enabled:
            # When follow audio is first enabled, automatically scroll to current position
            # This gives immediate feedback that the feature is working
            self.auto_scroll_to_current_position()
        else:
            # If we have a selected segment, highlight it and keep it highlighted
            if self.currently_selected_segment is not None:
                segments = self.table_widget.segments()
                for i, segment in enumerate(segments):
                    if segment.value("id") == self.currently_selected_segment.value("id"):
                        self.table_widget.highlight_and_scroll_to_row(i)
                        break

    def on_scroll_to_current_button_clicked(self):
        """Handle scroll to current button click"""
        if not self.current_media_player:
            return
        current_pos = self.current_media_player.position_ms
        segments = self.table_widget.segments()

        # Find the current segment based on audio position
        current_segment_index = 0
        current_segment = segments[0]
        for i, segment in enumerate(segments):
            if segment.value("start_time") <= current_pos < segment.value("end_time"):
                current_segment_index = i
                current_segment = segment
                break

        # Workaround for scrolling to already selected segment
        if self.currently_selected_segment and self.currently_selected_segment.value("id") == current_segment.value('id'):
            self.highlight_table_match(0)

        if self.currently_selected_segment is None:
            self.highlight_table_match(0)

        if current_segment_index == 0 and len(segments) > 1:
            self.highlight_table_match(1)

        self.highlight_table_match(current_segment_index)
        self.current_media_player.set_position(current_pos)

    def auto_scroll_to_current_position(self):
        """
        Automatically scroll to the current audio position.
        This is used when follow audio is first enabled to give immediate feedback.
        """
        try:
            # Only scroll if we're in timestamps view mode (table is visible)
            if self.view_mode != ViewMode.TIMESTAMPS:
                return

            if not self.current_media_player:
                return
            current_pos = self.current_media_player.position_ms
            segments = self.table_widget.segments()

            # Find the current segment based on audio position
            current_segment = next(
                (segment for segment in segments
                 if segment.value("start_time") <= current_pos < segment.value("end_time")),
                None
            )

            if current_segment is not None:
                # Find the row index and scroll to it
                for i, segment in enumerate(segments):
                    if segment.value("id") == current_segment.value("id"):
                        # Use all available scrolling methods to ensure visibility
                        # Method 1: Use the table widget's built-in scrolling method
                        self.table_widget.highlight_and_scroll_to_row(i)
                        break

        except Exception:
            pass  # Silently handle any errors

    def event(self, event):
        result = super().event(event)
        # An explicit minimum width overrides the layout's own minimum, so keep
        # it in sync to avoid cropping controls (e.g. the playback controls
        # row, whose width depends on the UI language) when the window is
        # narrowed. Layout requests follow rows being shown or hidden.
        if event.type() == QEvent.Type.LayoutRequest and self.layout() is not None:
            minimum_width = max(self.MINIMUM_WIDTH, self.layout().minimumSize().width())
            if minimum_width != self.minimumWidth():
                self.setMinimumWidth(minimum_width)
        return result

    def resizeEvent(self, event):
        """Save geometry when widget is resized"""
        self.save_geometry()
        self.save_splitter_sizes()
        super().resizeEvent(event)

    def _mark_modified(self, *_args) -> None:
        self.modified = True

    def _on_dialog_saved(self, transcription_id: UUID) -> None:
        """The resize or speaker identification tool saved its result."""
        # Saved over this transcript rather than as a new one
        if transcription_id == self.transcription.id_as_uuid:
            self.modified = True
        self.close()

    def _commit_open_editor(self) -> None:
        """Save a cell that is still being edited, so the edit is not lost."""
        if self.table_widget.state() != QAbstractItemView.State.EditingState:
            return
        # Cell editors are created on the table's viewport
        for editor in self.table_widget.viewport().findChildren(
            QWidget, options=Qt.FindChildOption.FindDirectChildrenOnly
        ):
            self.table_widget.commitData(editor)
            self.table_widget.closeEditor(
                editor, QAbstractItemDelegate.EndEditHint.NoHint
            )

    def closeEvent(self, event):
        """Save geometry when widget is closed"""
        self._commit_open_editor()

        self.save_geometry()

        # save splitter sizes before closing
        self.save_splitter_sizes()

        self.hide()

        # Closed rather than only stopped, as Qt sends no close event to child
        # widgets: their closeEvent() releases the decoders and audio streams,
        # which would otherwise outlive the window
        self.audio_player.close()
        if self.video_player:
            self.video_player.close()

        if self.transcription_resizer_dialog:
            self.transcription_resizer_dialog.close()

        if self.speaker_identification_dialog:
            self.speaker_identification_dialog.close()

        self.translator.stop()
        self.translation_thread.quit()

        # Only wait if thread is actually running
        if self.translation_thread.isRunning():
            # An in-flight translation request can take up to
            # TRANSLATION_TIMEOUT_SECONDS, too long to keep the window open,
            # so only give the thread a short grace period to finish
            if not self.translation_thread.wait(10_000):
                logging.warning(
                    "Translation thread did not finish gracefully, terminating")
                # Force terminate the thread if it doesn't stop
                self.translation_thread.terminate()
                # Give it a brief moment to terminate
                if not self.translation_thread.wait(1_000):
                    logging.error("Translation thread could not be terminated")

        # Once, a viewer closed on quit may have been closed already
        if not self._viewer_closed_emitted:
            self._viewer_closed_emitted = True
            self.viewer_closed.emit(self.transcription.id_as_uuid, self.modified)

        super().closeEvent(event)

    def save_geometry(self):
        """Save the widget geometry to settings"""
        self.settings.begin_group(Settings.Key.TRANSCRIPTION_VIEWER)
        self.settings.settings.setValue("geometry", self.saveGeometry())
        self.settings.end_group()

    def load_geometry(self):
        """Load the widget geometry from settings"""
        self.settings.begin_group(Settings.Key.TRANSCRIPTION_VIEWER)
        geometry = self.settings.settings.value("geometry")
        if geometry is not None:
            self.restoreGeometry(geometry)
        else:
            # Default size if no saved geometry
            self.resize(1000, 800)
        self.settings.end_group()

    def save_splitter_sizes(self):
        """Save splitter sizes to settings"""
        if not hasattr(self, 'media_splitter'):
            return

        sizes = self.media_splitter.sizes()
        self.settings.begin_group(Settings.Key.TRANSCRIPTION_VIEWER)

        # Save separately for video and audio
        if self.current_media_player == self.video_player:
            self.settings.settings.setValue("video_splitter_sizes", sizes)
        else:
            self.settings.settings.setValue("audio_splitter_sizes", sizes)

        self.settings.end_group()

    def load_splitter_sizes(self):
        """Load splitter sizes from settings"""
        if not hasattr(self, 'media_splitter'):
            return

        self.settings.begin_group(Settings.Key.TRANSCRIPTION_VIEWER)

        # Load sizes based on media type
        if self.current_media_player == self.video_player:
            sizes = self.settings.settings.value("video_splitter_sizes")
            if sizes is None:
                sizes = [800, 200]
        else:
            sizes = self.settings.settings.value("audio_splitter_sizes")
            if sizes is None:
                sizes = [950, 50]

        self.settings.end_group()

        # Apply sizes
        if sizes:
            sizes = [int(s) for s in sizes]
            # setSizes() does not respect the player's maximum height, so a
            # stale saved size would leave empty space below the audio player
            # and squeeze the transcript table. Give the excess to the table.
            if not self.is_video and len(sizes) == 2:
                table_size, player_size = sizes
                capped_player_size = min(player_size, self.AUDIO_PLAYER_MAX_HEIGHT)
                sizes = [table_size + player_size - capped_player_size, capped_player_size]
            self.media_splitter.setSizes(sizes)

    def on_splitter_moved(self, pos: int, index: int):
        """Called when user moves the splitter"""
        # Save sizes after a short delay to avoid saving on every pixel move
        QTimer.singleShot(100, self.save_splitter_sizes)
