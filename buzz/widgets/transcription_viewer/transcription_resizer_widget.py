import json
import re
import os
import logging
import srt
from srt_equalizer import srt_equalizer
from typing import Optional
from uuid import UUID
from PyQt6.QtCore import Qt, QThread, QObject, pyqtSignal
from PyQt6.QtGui import QFont
from PyQt6.QtWidgets import (
    QWidget,
    QFormLayout,
    QVBoxLayout,
    QHBoxLayout,
    QLabel,
    QSpinBox,
    QPushButton,
    QCheckBox,
    QGroupBox,
    QSpacerItem,
    QSizePolicy,
)
from buzz.locale import _
from buzz import whisper_audio
from buzz.db.entity.transcription import Transcription
from buzz.db.service.transcription_service import TranscriptionService
from buzz.paths import file_path_as_title
from buzz.settings.settings import Settings
from buzz.speaker_transcript import regrouped_segments, segment_speakers
from buzz.widgets.line_edit import LineEdit
from buzz.transcriber.transcriber import (
    Segment,
    join_words,
    segment_separator,
    strip_segments,
)
from buzz.widgets.preferences_dialog.models.file_transcription_preferences import (
    FileTranscriptionPreferences,
)


SENTENCE_END = re.compile(r'.*[.!?。！？।۔؟]')


class TranscriptionWorker(QObject):
    finished = pyqtSignal(list)
    failed = pyqtSignal(str)

    def __init__(self, transcription, transcription_options, transcription_service, regroup_string: str):
        super().__init__()
        self.transcription = transcription
        self.transcription_options = transcription_options
        self.transcription_service = transcription_service
        self.regroup_string = regroup_string
        # Speaker of each segment, set by get_transcript
        self.speakers = []

    def _separator(self) -> str:
        # Only word-level transcripts are merged
        return segment_separator(
            self.transcription.language,
            self.transcription.task,
            True,
            self.transcription.id,
        )

    def get_transcript(self, audio, **kwargs) -> dict:
        buzz_segments = self.transcription_service.get_transcription_segments(
            transcription_id=self.transcription.id_as_uuid
        )

        separator = self._separator()
        word_texts = join_words([segment.text for segment in buzz_segments], separator)

        self.speakers = segment_speakers(buzz_segments)
        next_speakers = self.speakers[1:] + self.speakers[-1:]

        segments = []
        words = []
        text = ""
        for index, (buzz_segment, word_text) in enumerate(zip(buzz_segments, word_texts)):
            speaker_changes = self.speakers[index] != next_speakers[index]
            words.append({
                'word': word_text,
                'start': buzz_segment.start_time / 1000,
                'end': buzz_segment.end_time / 1000,
                # Used by regrouped_segments to find the speaker
                'tokens': [index],
                # Keeps stable-ts from merging the next speaker's words
                'right_locked': speaker_changes,
            })
            text += word_text

            if speaker_changes or SENTENCE_END.match(buzz_segment.text):
                segments.append({
                    'text': text,
                    'words': words
                })
                words = []
                text = ""

        # Add any remaining words that weren't terminated by sentence-ending punctuation
        if words:
            segments.append({
                'text': text,
                'words': words
            })

        return {
            'language': self.transcription.language,
            'segments': segments
        }

    def run(self):
        try:
            segments = self.merge()
        except Exception as e:
            logging.error(f"Error in TranscriptionWorker: {e}")
            self.failed.emit(str(e))
            return

        self.finished.emit(segments)

    def merge(self) -> list:
        transcription_file = self.transcription.file
        transcription_file_exists = os.path.exists(transcription_file)

        # TODO - Fix VAD and Silence suppression that fails to work/download Vad model in compilded form on Mac and Windows

        import stable_whisper  # imports torch, so keep it out of app startup

        result = stable_whisper.transcribe_any(
            self.get_transcript,
            audio = whisper_audio.load_audio(transcription_file),
            input_sr=whisper_audio.SAMPLE_RATE,
            # vad=transcription_file_exists,
            # suppress_silence=transcription_file_exists,
            vad=False,
            suppress_silence=False,
            regroup=self.regroup_string,
            check_sorted=False,
        )

        segments = regrouped_segments(result, self.speakers)
        separator = self._separator()
        if not separator:
            strip_segments(segments, separator)

        return segments


class TranscriptionResizerWidget(QWidget):
    resize_button_clicked = pyqtSignal()
    # Emitted along with transcriptions_updated_signal, which all open viewers
    # share, for the viewer that opened this dialog
    transcriptions_updated = pyqtSignal(UUID)
    transcription: Transcription
    settings = Settings()
    # Dialogs with a merge in progress. The viewer that opened a dialog may be
    # closed or replaced meanwhile, and without another reference the dialog
    # would be freed with its thread still running, which aborts the app.
    _running_merges: set["TranscriptionResizerWidget"] = set()

    def __init__(
        self,
        transcription: Transcription,
        transcription_service: TranscriptionService,
        parent: Optional["QWidget"] = None,
        flags: Qt.WindowType = Qt.WindowType.Widget,
        transcriptions_updated_signal: Optional[pyqtSignal] = None,
    ) -> None:
        super().__init__(parent, flags)
        self.transcription = transcription
        self.transcription_service = transcription_service
        self.transcriptions_updated_signal = transcriptions_updated_signal

        self.new_transcript_id = None
        self.thread = None
        self.worker = None
        # Set when the app quits, as the database may be closed by the time
        # the result of a merge arrives
        self.merge_abandoned = False

        self.setMinimumWidth(600)
        self.setMinimumHeight(300)

        self.setWindowTitle(file_path_as_title(transcription.file))

        preferences = self.load_preferences()

        (
            self.transcription_options,
            self.file_transcription_options,
        ) = preferences.to_transcription_options(
            openai_access_token=''
        )

        layout = QFormLayout(self)

        self._setup_settings_section(layout)

        self._setup_extend_section(layout)

        self._setup_resize_section(layout)

        self._setup_merge_section(layout)

        self.setLayout(layout)

    def _setup_settings_section(self, layout: QFormLayout):
        settings_label = QLabel(_("Settings"), self)
        font = settings_label.font()
        font.setWeight(QFont.Weight.Bold)
        settings_label.setFont(font)
        layout.addRow(settings_label)

        settings_group_box = QGroupBox(self)
        settings_layout = QVBoxLayout(settings_group_box)

        self.create_new_transcript_checkbox = QCheckBox(_("Create new transcript"))
        self.create_new_transcript_checkbox.setChecked(
            self.settings.value(
                Settings.Key.TRANSCRIPTION_RESIZER_CREATE_NEW_TRANSCRIPT, True
            )
        )
        self.create_new_transcript_checkbox.toggled.connect(
            self.on_create_new_transcript_toggled
        )
        settings_layout.addWidget(self.create_new_transcript_checkbox)

        layout.addRow(settings_group_box)

        settings_spacer = QSpacerItem(
            0, 10, QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Fixed
        )
        layout.addItem(settings_spacer)

    def _setup_extend_section(self, layout: QFormLayout):
        extend_label = QLabel(_("Extend end time"), self)
        font = extend_label.font()
        font.setWeight(QFont.Weight.Bold)
        extend_label.setFont(font)
        layout.addRow(extend_label)

        extend_group_box = QGroupBox(self)
        extend_layout = QVBoxLayout(extend_group_box)

        self.extend_row = QHBoxLayout()

        self.extend_amount_label = QLabel(_("Extend endings by up to (seconds)"), self)

        self.extend_amount_input = LineEdit("0.2", self)
        self.extend_amount_input.setMaximumWidth(60)

        self.extend_button = QPushButton(_("Extend endings"))
        self.extend_button.clicked.connect(self.on_extend_button_clicked)

        self.extend_row.addWidget(self.extend_amount_label)
        self.extend_row.addWidget(self.extend_amount_input)
        self.extend_row.addWidget(self.extend_button)

        extend_layout.addLayout(self.extend_row)

        layout.addRow(extend_group_box)

        spacer1 = QSpacerItem(0, 10, QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Fixed)
        layout.addItem(spacer1)

    def _setup_resize_section(self, layout: QFormLayout):
        resize_label = QLabel(_("Resize Options"), self)
        font = resize_label.font()
        font.setWeight(QFont.Weight.Bold)
        resize_label.setFont(font)
        layout.addRow(resize_label)

        resize_group_box = QGroupBox(self)
        resize_layout = QVBoxLayout(resize_group_box)

        self.resize_row = QHBoxLayout()

        self.desired_subtitle_length_label = QLabel(_("Desired subtitle length"), self)

        self.target_chars_spin_box = QSpinBox(self)
        self.target_chars_spin_box.setMinimum(1)
        self.target_chars_spin_box.setMaximum(100)
        self.target_chars_spin_box.setValue(42)

        self.resize_button = QPushButton(_("Resize"))
        self.resize_button.clicked.connect(self.on_resize_button_clicked)

        self.resize_row.addWidget(self.desired_subtitle_length_label)
        self.resize_row.addWidget(self.target_chars_spin_box)
        self.resize_row.addWidget(self.resize_button)

        resize_layout.addLayout(self.resize_row)

        resize_group_box.setEnabled(self.transcription.word_level_timings != 1)
        if self.transcription.word_level_timings == 1:
            resize_group_box.setToolTip(_("Available only if word level timings were disabled during transcription"))

        layout.addRow(resize_group_box)

        spacer2 = QSpacerItem(0, 10, QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Fixed)
        layout.addItem(spacer2)

    def _setup_merge_section(self, layout: QFormLayout):
        merge_options_label = QLabel(_("Merge Options"), self)
        font = merge_options_label.font()
        font.setWeight(QFont.Weight.Bold)
        merge_options_label.setFont(font)
        layout.addRow(merge_options_label)

        merge_options_group_box = QGroupBox(self)
        merge_options_layout = QVBoxLayout(merge_options_group_box)

        self.merge_options_row = QVBoxLayout()

        self.merge_by_gap = QCheckBox(_("Merge by gap"))
        self.merge_by_gap.setChecked(True)
        self.merge_by_gap.setMinimumWidth(250)
        self.merge_by_gap_input = LineEdit("0.2", self)
        merge_by_gap_layout = QHBoxLayout()
        merge_by_gap_layout.addWidget(self.merge_by_gap)
        merge_by_gap_layout.addWidget(self.merge_by_gap_input)

        self.split_by_punctuation = QCheckBox(_("Split by punctuation"))
        self.split_by_punctuation.setChecked(True)
        self.split_by_punctuation.setMinimumWidth(250)
        # The danda goes before the Arabic marks, or Qt would show the field right to left
        self.split_by_punctuation_input = LineEdit(".* /./. /。/?/? /？/!/! /！/। /۔ /؟ /,/, ", self)
        split_by_punctuation_layout = QHBoxLayout()
        split_by_punctuation_layout.addWidget(self.split_by_punctuation)
        split_by_punctuation_layout.addWidget(self.split_by_punctuation_input)

        self.split_by_max_length = QCheckBox(_("Split by max length"))
        self.split_by_max_length.setChecked(True)
        self.split_by_max_length.setMinimumWidth(250)
        self.split_by_max_length_input = LineEdit("42", self)
        split_by_max_length_layout = QHBoxLayout()
        split_by_max_length_layout.addWidget(self.split_by_max_length)
        split_by_max_length_layout.addWidget(self.split_by_max_length_input)

        self.merge_options_row.addLayout(merge_by_gap_layout)
        self.merge_options_row.addLayout(split_by_punctuation_layout)
        self.merge_options_row.addLayout(split_by_max_length_layout)

        self.merge_button = QPushButton(_("Merge"))
        self.merge_button.clicked.connect(self.on_merge_button_clicked)

        self.merge_options_row.addWidget(self.merge_button)

        merge_options_layout.addLayout(self.merge_options_row)

        merge_options_group_box.setEnabled(self.transcription.word_level_timings == 1)
        if self.transcription.word_level_timings != 1:
            merge_options_group_box.setToolTip(_("Available only if word level timings were enabled during transcription"))

        layout.addRow(merge_options_group_box)

    def on_create_new_transcript_toggled(self, checked: bool):
        self.settings.set_value(
            Settings.Key.TRANSCRIPTION_RESIZER_CREATE_NEW_TRANSCRIPT, checked
        )

    def save_segments(self, segments):
        if self.create_new_transcript_checkbox.isChecked():
            transcript_id = self.transcription_service.copy_transcription_with_segments(
                self.transcription.id_as_uuid, segments
            )
        else:
            transcript_id = self.transcription.id_as_uuid
            self.transcription_service.replace_transcription_segments(
                transcript_id, segments
            )

        self._emit_transcriptions_updated(transcript_id)

    def _emit_transcriptions_updated(self, transcript_id: UUID):
        if self.transcriptions_updated_signal:
            self.transcriptions_updated_signal.emit(transcript_id)
        self.transcriptions_updated.emit(transcript_id)

    def load_preferences(self):
        self.settings.settings.beginGroup("file_transcriber")
        preferences = FileTranscriptionPreferences.load(settings=self.settings.settings)
        self.settings.settings.endGroup()
        return preferences

    def on_resize_button_clicked(self):
        segments = self.transcription_service.get_transcription_segments(
            transcription_id=self.transcription.id_as_uuid
        )

        resized_segments = []
        last_index = 0

        # Limit each subtitle to a maximum character length, splitting into
        # multiple subtitle items if necessary.
        for segment in segments:
            subtitle = srt.Subtitle(
                index=segment.id,
                start=segment.start_time,
                end=segment.end_time,
                content=segment.text
            )
            new_subs = srt_equalizer.split_subtitle(
                sub=subtitle, target_chars=self.target_chars_spin_box.value(), start_from_index=last_index, method="punctuation")
            last_index = new_subs[-1].index

            # There is no telling which part of a translation belongs to which
            # piece, so only segments that stay whole can keep theirs
            translation = (segment.translation or "") if len(new_subs) == 1 else ""

            resized_segments.extend(
                Segment(
                    start=round(sub.start),
                    end=round(sub.end),
                    text=sub.content,
                    translation=translation,
                    speaker=segment.speaker or "",
                    metadata=json.loads(segment.metadata or "[]"),
                )
                for sub in new_subs
                # The splitter can return empty pieces that last no time. Text
                # that lasts no time stays, e.g. a transcript reused from a TXT
                # file or returned by an API without timestamps.
                if sub.content.strip() or round(sub.start) != round(sub.end)
            )

        self.save_segments(resized_segments)

    def on_extend_button_clicked(self):
        try:
            extend_amount_seconds = float(self.extend_amount_input.text())
        except ValueError:
            extend_amount_seconds = 0.2

        # Convert seconds to milliseconds (internal time unit)
        extend_amount = int(extend_amount_seconds * 1000)

        segments = self.transcription_service.get_transcription_segments(
            transcription_id=self.transcription.id_as_uuid
        )

        extended_segments = []
        for i, segment in enumerate(segments):
            new_end = segment.end_time + extend_amount

            # Ensure segment end doesn't exceed start of next segment
            if i < len(segments) - 1:
                next_start = segments[i + 1].start_time
                new_end = min(new_end, next_start)

            extended_segments.append(
                Segment(
                    start=segment.start_time,
                    end=new_end,
                    text=segment.text,
                    translation=segment.translation or "",
                    speaker=segment.speaker or "",
                    metadata=json.loads(segment.metadata or "[]"),
                )
            )

        self.save_segments(extended_segments)

    def on_merge_button_clicked(self):
        if self.create_new_transcript_checkbox.isChecked():
            self.new_transcript_id = self.transcription_service.copy_transcription(
                self.transcription.id_as_uuid
            )
            self.transcription_service.update_transcription_progress(self.new_transcript_id, 0.0)

            self._emit_transcriptions_updated(self.new_transcript_id)
        else:
            self.new_transcript_id = self.transcription.id_as_uuid

        regroup_string = ''
        if self.merge_by_gap.isChecked():
            regroup_string += f'mg={self.merge_by_gap_input.text()}'

            if self.split_by_max_length.isChecked():
                regroup_string += f'++{self.split_by_max_length_input.text()}+1'

        if self.split_by_punctuation.isChecked():
            if regroup_string:
                regroup_string += '_'
            regroup_string += f'sp={self.split_by_punctuation_input.text()}'

        if self.split_by_max_length.isChecked():
            if regroup_string:
                regroup_string += '_'
            regroup_string += f'sl={self.split_by_max_length_input.text()}'

        regroup_string = os.getenv("BUZZ_MERGE_REGROUP_RULE", regroup_string)

        self.hide()

        self.thread = QThread()
        self.worker = TranscriptionWorker(
            self.transcription,
            self.transcription_options,
            self.transcription_service,
            regroup_string
        )
        self.worker.moveToThread(self.thread)
        self.thread.started.connect(self.worker.run)
        self.worker.finished.connect(self.thread.quit)
        self.worker.finished.connect(self.worker.deleteLater)
        self.thread.finished.connect(self.thread.deleteLater)
        self.worker.finished.connect(self.on_transcription_completed)
        self.worker.failed.connect(self.thread.quit)
        self.worker.failed.connect(self.worker.deleteLater)
        self.worker.failed.connect(self.on_transcription_failed)
        self.thread.finished.connect(self._on_merge_thread_finished)

        self._running_merges.add(self)
        self.thread.start()

    def _on_merge_thread_finished(self):
        self._running_merges.discard(self)

    @classmethod
    def stop_running_merges(cls):
        """Abandon the merges in progress, for when the app quits.

        Their new transcripts are marked as canceled on the next start, and
        merges in place keep the old segments."""
        merges = list(cls._running_merges)
        for merge in merges:
            merge.merge_abandoned = True
            merge.thread.quit()

        for merge in merges:
            if not merge.thread.wait(10_000):
                logging.warning("Merge thread did not finish within 10s timeout, terminating")
                merge.thread.terminate()
                if not merge.thread.wait(2_000):
                    logging.error("Merge thread could not be terminated")
                    continue
            cls._running_merges.discard(merge)

    def on_transcription_completed(self, segments):
        if self.merge_abandoned:
            return

        if self.new_transcript_id is not None:
            creates_new_transcript = self.create_new_transcript_checkbox.isChecked()
            try:
                if creates_new_transcript:
                    self.transcription_service.update_transcription_as_completed(self.new_transcript_id, segments)
                else:
                    self.transcription_service.replace_transcription_segments(self.new_transcript_id, segments)
            except Exception as e:
                logging.error(f"Failed to save merged segments: {e}")
                # The copy was shown as in progress while merging; don't leave
                # it stuck there. An in-place merge keeps the old segments.
                if creates_new_transcript:
                    self.transcription_service.update_transcription_as_failed(self.new_transcript_id, str(e))

            self._emit_transcriptions_updated(self.new_transcript_id)

        self.close()

    def on_transcription_failed(self, error: str):
        if self.merge_abandoned:
            return

        # An in-place merge has changed nothing yet, so only the new copy,
        # shown as in progress while merging, needs an update
        if self.new_transcript_id != self.transcription.id_as_uuid:
            self.transcription_service.update_transcription_as_failed(
                self.new_transcript_id, error
            )
            self._emit_transcriptions_updated(self.new_transcript_id)

        self.close()

    def closeEvent(self, event):
        self.hide()

        super().closeEvent(event)
