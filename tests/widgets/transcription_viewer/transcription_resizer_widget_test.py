import uuid
from unittest.mock import patch

import pytest
from pytestqt.qtbot import QtBot
from PyQt6.QtSql import QSqlQuery

from buzz.db.entity.transcription import Transcription
from buzz.db.entity.transcription_segment import TranscriptionSegment
from buzz.model_loader import ModelType, WhisperModelSize
from buzz.settings.settings import Settings
from buzz.transcriber.transcriber import Task
from buzz.widgets.transcription_viewer.transcription_resizer_widget import (
    TranscriptionResizerWidget,
)
from tests.audio import test_audio_path


class TestTranscriptionResizerWidgetCreateNewTranscript:
    """Tests for the "Create new transcript" preference."""

    @pytest.fixture()
    def transcription(
        self, transcription_dao, transcription_segment_dao
    ) -> Transcription:
        id = uuid.uuid4()
        transcription_dao.insert(
            Transcription(
                id=str(id),
                status="completed",
                file=test_audio_path,
                task=Task.TRANSCRIBE.value,
                model_type=ModelType.WHISPER.value,
                whisper_model_size=WhisperModelSize.TINY.value,
                word_level_timings=0,
            )
        )
        # Long segment so resize will split it into multiple subtitles.
        transcription_segment_dao.insert(
            TranscriptionSegment(
                0,
                5000,
                "This is a fairly long sentence that should be split into "
                "several smaller subtitle entries when resized.",
                "",
                str(id),
            )
        )
        return transcription_dao.find_by_id(str(id))

    @pytest.fixture(autouse=True)
    def _reset_setting(self):
        settings = TranscriptionResizerWidget.settings
        settings.settings.remove(
            Settings.Key.TRANSCRIPTION_RESIZER_CREATE_NEW_TRANSCRIPT.value
        )
        settings.settings.sync()
        yield
        settings.settings.remove(
            Settings.Key.TRANSCRIPTION_RESIZER_CREATE_NEW_TRANSCRIPT.value
        )
        settings.settings.sync()

    def _transcription_count(self, dao) -> int:
        query = QSqlQuery("SELECT COUNT(*) FROM transcription", dao.db)
        query.next()
        return query.value(0)

    def _make_widget(self, qtbot, transcription, transcription_service):
        widget = TranscriptionResizerWidget(
            transcription=transcription,
            transcription_service=transcription_service,
        )
        qtbot.add_widget(widget)
        return widget

    def test_checkbox_defaults_to_checked(
        self, qtbot: QtBot, transcription, transcription_service
    ):
        widget = self._make_widget(qtbot, transcription, transcription_service)

        assert widget.create_new_transcript_checkbox.isChecked()

    def test_toggling_checkbox_persists_to_settings(
        self, qtbot: QtBot, transcription, transcription_service
    ):
        widget = self._make_widget(qtbot, transcription, transcription_service)

        # Verify that toggling persists the setting by spying on ``set_value``.
        # Asserting on a QSettings round-trip is unreliable on Windows when the
        # whole suite runs (the shared "OrganizationDefaults" registry scope is
        # mutated by other tests), so we assert the persistence call directly.
        # ``setChecked(True)`` first guarantees a real state transition so the
        # ``toggled`` signal always fires regardless of the loaded state.
        widget.create_new_transcript_checkbox.setChecked(True)

        with patch.object(widget.settings, "set_value") as mock_set_value:
            widget.create_new_transcript_checkbox.setChecked(False)

        mock_set_value.assert_called_once_with(
            Settings.Key.TRANSCRIPTION_RESIZER_CREATE_NEW_TRANSCRIPT, False
        )

    def test_checkbox_loads_state_from_settings(
        self, qtbot: QtBot, transcription, transcription_service
    ):
        # Asserting on a real QSettings round-trip is unreliable on Windows when
        # the whole suite runs (the shared "OrganizationDefaults" registry scope
        # is mutated by other tests), so we patch the settings read directly to
        # verify the widget applies the stored preference to the checkbox.
        original_value = TranscriptionResizerWidget.settings.value

        def fake_value(key, default_value, value_type=None):
            if key == Settings.Key.TRANSCRIPTION_RESIZER_CREATE_NEW_TRANSCRIPT:
                return False
            return original_value(key, default_value, value_type)

        with patch.object(
            TranscriptionResizerWidget.settings, "value", side_effect=fake_value
        ):
            widget = self._make_widget(qtbot, transcription, transcription_service)

        assert not widget.create_new_transcript_checkbox.isChecked()

    def test_resize_creates_new_transcript_when_checked(
        self,
        qtbot: QtBot,
        transcription,
        transcription_service,
        transcription_dao,
    ):
        widget = self._make_widget(qtbot, transcription, transcription_service)
        widget.create_new_transcript_checkbox.setChecked(True)

        count_before = self._transcription_count(transcription_dao)

        widget.on_resize_button_clicked()

        assert self._transcription_count(transcription_dao) == count_before + 1

    def test_resize_updates_in_place_when_unchecked(
        self,
        qtbot: QtBot,
        transcription,
        transcription_service,
        transcription_dao,
    ):
        widget = self._make_widget(qtbot, transcription, transcription_service)
        widget.create_new_transcript_checkbox.setChecked(False)

        count_before = self._transcription_count(transcription_dao)

        widget.on_resize_button_clicked()

        # No new transcription created.
        assert self._transcription_count(transcription_dao) == count_before

        # Segments of the existing transcription were replaced (and split).
        segments = transcription_service.get_transcription_segments(
            transcription.id_as_uuid
        )
        assert len(segments) > 1


class TestTranscriptionResizerWidgetKeepsSegmentDetails:
    """Resizing and extending only change timings and split texts, the speakers,
    translations and metadata of the segments must survive."""

    long_text = (
        "This is a fairly long sentence that should be split into "
        "several smaller subtitle entries when resized."
    )
    anna_metadata = '[{"confidence": "0.21"}]'
    ben_metadata = '[{"review_reason": "Iespējams atkārtojums"}, {"confidence": "0.35"}]'
    zanis_metadata = '[{"review_reason": "可能重复"}]'

    @pytest.fixture()
    def transcription(
        self, transcription_dao, transcription_segment_dao
    ) -> Transcription:
        id = uuid.uuid4()
        transcription_dao.insert(
            Transcription(
                id=str(id),
                status="completed",
                file=test_audio_path,
                task=Task.TRANSCRIBE.value,
                model_type=ModelType.WHISPER.value,
                whisper_model_size=WhisperModelSize.TINY.value,
                word_level_timings=0,
            )
        )
        for start, end, text, translation, speaker, metadata in (
            (0, 1000, "Hello.", "Hallo.", "Anna", self.anna_metadata),
            (2000, 7000, self.long_text, "Ein längerer Satz.", "Ben", self.ben_metadata),
            (8000, 13000, self.long_text, "一个长句子。", "Žanis", self.zanis_metadata),
        ):
            transcription_segment_dao.insert(
                TranscriptionSegment(
                    start,
                    end,
                    text,
                    translation,
                    str(id),
                    speaker=speaker,
                    metadata=metadata,
                )
            )
        return transcription_dao.find_by_id(str(id))

    @pytest.fixture(params=[True, False], ids=["new transcript", "in place"])
    def saved_segments(self, request, qtbot, transcription, transcription_service):
        """Press a button of the dialog and return the segments it saved."""

        def run(click):
            updated_ids = []
            widget = TranscriptionResizerWidget(
                transcription=transcription,
                transcription_service=transcription_service,
            )
            qtbot.add_widget(widget)
            widget.transcriptions_updated.connect(updated_ids.append)
            with patch.object(widget.settings, "set_value"):
                widget.create_new_transcript_checkbox.setChecked(request.param)

            click(widget)

            assert (updated_ids[0] != transcription.id_as_uuid) == request.param
            return transcription_service.get_transcription_segments(updated_ids[0])

        return run

    def test_extend_keeps_speaker_translation_and_metadata(self, saved_segments):
        segments = saved_segments(lambda widget: widget.on_extend_button_clicked())

        assert [
            (s.start_time, s.end_time, s.text, s.translation, s.speaker, s.metadata)
            for s in segments
        ] == [
            (0, 1200, "Hello.", "Hallo.", "Anna", self.anna_metadata),
            (2000, 7200, self.long_text, "Ein längerer Satz.", "Ben", self.ben_metadata),
            (8000, 13200, self.long_text, "一个长句子。", "Žanis", self.zanis_metadata),
        ]

    def test_extend_does_not_shorten_overlapping_segments(
        self, saved_segments, transcription, transcription_segment_dao
    ):
        # Two people talking at once, the second one cuts in at 15000
        for start, end, text in (
            (14000, 18000, "As I was saying"),
            (15000, 16000, "Wait!"),
        ):
            transcription_segment_dao.insert(
                TranscriptionSegment(start, end, text, "", transcription.id)
            )

        segments = saved_segments(lambda widget: widget.on_extend_button_clicked())

        assert [(s.start_time, s.end_time, s.text) for s in segments[-2:]] == [
            (14000, 18000, "As I was saying"),
            (15000, 16200, "Wait!"),
        ]

    def test_resize_keeps_speaker_and_metadata_of_split_segments(self, saved_segments):
        segments = saved_segments(lambda widget: widget.on_resize_button_clicked())

        whole, *pieces = segments
        assert (whole.text, whole.translation, whole.speaker, whole.metadata) == (
            "Hello.",
            "Hallo.",
            "Anna",
            self.anna_metadata,
        )
        for start, end, speaker, metadata in (
            (2000, 7000, "Ben", self.ben_metadata),
            (8000, 13000, "Žanis", self.zanis_metadata),
        ):
            own_pieces = [p for p in pieces if start <= p.start_time < end]
            assert len(own_pieces) > 1
            assert {(p.speaker, p.metadata) for p in own_pieces} == {(speaker, metadata)}
        # The translation of the whole segment fits none of its pieces
        assert {piece.translation for piece in pieces} == {""}

    @pytest.mark.parametrize("button", ["extend_button", "resize_button"])
    def test_segment_without_details_is_saved_with_empty_ones(
        self, saved_segments, transcription, transcription_segment_dao, button
    ):
        transcription_segment_dao.insert(
            TranscriptionSegment(
                14000, 15000, "Bye.", None, transcription.id, speaker=None, metadata=None
            )
        )

        segments = saved_segments(lambda widget: getattr(widget, button).click())

        last = segments[-1]
        assert (last.text, last.translation, last.speaker, last.metadata) == (
            "Bye.",
            "",
            "",
            "[]",
        )

    def test_resize_keeps_text_of_segments_without_duration(
        self, saved_segments, transcription, transcription_segment_dao
    ):
        # Text from a TXT file or an API without timestamps is one such segment
        for start, end, text in (
            (14000, 14000, "Bye."),
            (15000, 15000, self.long_text),
            # Too short to give each piece its own millisecond
            (16000, 16001, self.long_text),
        ):
            transcription_segment_dao.insert(
                TranscriptionSegment(start, end, text, "", transcription.id)
            )

        segments = saved_segments(lambda widget: widget.on_resize_button_clicked())

        for start, text in (
            (14000, "Bye."),
            (15000, self.long_text),
            (16000, self.long_text),
        ):
            pieces = [s for s in segments if start <= s.start_time < start + 1000]
            assert " ".join(piece.text for piece in pieces) == text
            assert all(len(piece.text) <= 42 for piece in pieces)

    @pytest.mark.parametrize("end_time", [15000, 14000])
    def test_resize_skips_empty_pieces(
        self, saved_segments, transcription, transcription_segment_dao, end_time
    ):
        # The splitter puts an empty piece before a first word that is too long.
        # It leaves the word whole, so the existing translation still applies.
        long_word = "a" * 50
        translation = "Translated long word"
        transcription_segment_dao.insert(
            TranscriptionSegment(
                14000,
                end_time,
                long_word,
                translation,
                transcription.id,
                speaker="Anna",
                metadata=self.anna_metadata,
            )
        )

        segments = saved_segments(lambda widget: widget.on_resize_button_clicked())

        assert [
            (s.start_time, s.end_time, s.text, s.translation, s.speaker, s.metadata)
            for s in segments
            if s.start_time >= 14000
        ] == [(14000, end_time, long_word, translation, "Anna", self.anna_metadata)]
