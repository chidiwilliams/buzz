import json
from unittest.mock import Mock, patch
from uuid import UUID, uuid4

import pytest

from buzz import metadata_cache
from buzz.db.dao.transcription_dao import TranscriptionDAO
from buzz.db.dao.transcription_segment_dao import TranscriptionSegmentDAO
from buzz.db.service.transcription_service import TranscriptionService
from buzz.db.entity.transcription import Transcription
from buzz.transcriber.transcriber import Segment
from tests.transcriptions import all_transcription_ids


@pytest.fixture
def mock_transcription_dao():
    """Create a mock TranscriptionDAO for testing"""
    return Mock()


@pytest.fixture
def mock_transcription_segment_dao():
    """Create a mock TranscriptionSegmentDAO for testing"""
    return Mock()


@pytest.fixture
def transcription_service(mock_transcription_dao, mock_transcription_segment_dao):
    """Create a TranscriptionService instance for testing"""
    return TranscriptionService(mock_transcription_dao, mock_transcription_segment_dao)


@pytest.fixture
def sample_transcription():
    """Create a sample transcription for testing"""
    return Transcription(
        id=str(uuid4()),
        file="/path/to/test.mp3",
        status="completed",
        time_queued="2023-01-01T00:00:00",
        task="TRANSCRIBE",
        model_type="WHISPER",
        name="Test Transcription",
        notes="This is a test transcription"
    )


class TestTranscriptionService:
    @pytest.mark.parametrize(
        "method_name",
        [
            "update_transcription_as_completed",
            "update_transcription_as_skipped",
            "replace_transcription_segments",
        ],
    )
    def test_segment_metadata_is_persisted(
        self,
        transcription_service,
        mock_transcription_segment_dao,
        method_name,
    ):
        segment = Segment(
            start=100,
            end=500,
            text="Repeated phrase",
            metadata=[
                {"review_reason": "Possible repetition loop"},
                {"confidence": "0.21"},
            ],
        )

        getattr(transcription_service, method_name)(uuid4(), [segment])

        saved_segment = mock_transcription_segment_dao.insert.call_args.args[0]
        assert json.loads(saved_segment.metadata) == segment.metadata

    def test_update_transcription_name(self, transcription_service, mock_transcription_dao):
        """Test updating transcription name through service"""
        transcription_id = uuid4()
        new_name = "Updated Transcription Name"
        
        # Call the service method
        transcription_service.update_transcription_name(transcription_id, new_name)
        
        # Verify the DAO method was called with correct parameters
        mock_transcription_dao.update_transcription_name.assert_called_once_with(transcription_id, new_name)

    def test_update_transcription_notes(self, transcription_service, mock_transcription_dao):
        """Test updating transcription notes through service"""
        transcription_id = uuid4()
        new_notes = "Updated transcription notes with more details"

        # Call the service method
        transcription_service.update_transcription_notes(transcription_id, new_notes)

        # Verify the DAO method was called with correct parameters
        mock_transcription_dao.update_transcription_notes.assert_called_once_with(transcription_id, new_notes)

    def test_update_transcription_language(self, transcription_service, mock_transcription_dao):
        """Test updating transcription language through service"""
        transcription_id = uuid4()

        transcription_service.update_transcription_language(transcription_id, "lv")

        mock_transcription_dao.update_transcription_language.assert_called_once_with(
            transcription_id, "lv"
        )

    def test_update_transcription_name_with_empty_string(self, transcription_service, mock_transcription_dao):
        """Test updating transcription name to empty string"""
        transcription_id = uuid4()
        empty_name = ""
        
        # Call the service method
        transcription_service.update_transcription_name(transcription_id, empty_name)
        
        # Verify the DAO method was called with empty string
        mock_transcription_dao.update_transcription_name.assert_called_once_with(transcription_id, empty_name)

    def test_update_transcription_notes_with_empty_string(self, transcription_service, mock_transcription_dao):
        """Test updating transcription notes to empty string"""
        transcription_id = uuid4()
        empty_notes = ""
        
        # Call the service method
        transcription_service.update_transcription_notes(transcription_id, empty_notes)
        
        # Verify the DAO method was called with empty string
        mock_transcription_dao.update_transcription_notes.assert_called_once_with(transcription_id, empty_notes)

    def test_update_transcription_name_with_none(self, transcription_service, mock_transcription_dao):
        """Test updating transcription name to None"""
        transcription_id = uuid4()
        
        # Call the service method
        transcription_service.update_transcription_name(transcription_id, None)
        
        # Verify the DAO method was called with None
        mock_transcription_dao.update_transcription_name.assert_called_once_with(transcription_id, None)

    def test_update_transcription_notes_with_none(self, transcription_service, mock_transcription_dao):
        """Test updating transcription notes to None"""
        transcription_id = uuid4()
        
        # Call the service method
        transcription_service.update_transcription_notes(transcription_id, None)
        
        # Verify the DAO method was called with None
        mock_transcription_dao.update_transcription_notes.assert_called_once_with(transcription_id, None)

    def test_update_transcription_name_propagates_dao_exception(self, transcription_service, mock_transcription_dao):
        """Test that DAO exceptions are propagated from service"""
        transcription_id = uuid4()
        new_name = "Updated Name"
        
        # Configure the mock to raise an exception
        mock_transcription_dao.update_transcription_name.side_effect = Exception("Database error")
        
        # Call the service method and expect the exception to be raised
        with pytest.raises(Exception, match="Database error"):
            transcription_service.update_transcription_name(transcription_id, new_name)

    def test_update_transcription_notes_propagates_dao_exception(self, transcription_service, mock_transcription_dao):
        """Test that DAO exceptions are propagated from service"""
        transcription_id = uuid4()
        new_notes = "Updated notes"
        
        # Configure the mock to raise an exception
        mock_transcription_dao.update_transcription_notes.side_effect = Exception("Database error")
        
        # Call the service method and expect the exception to be raised
        with pytest.raises(Exception, match="Database error"):
            transcription_service.update_transcription_notes(transcription_id, new_notes)

    def test_update_transcription_name_with_string_uuid(self, transcription_service, mock_transcription_dao):
        """Test updating transcription name with string UUID (should be converted to UUID)"""
        transcription_id_str = str(uuid4())
        new_name = "Updated Name"
        
        # Call the service method
        transcription_service.update_transcription_name(transcription_id_str, new_name)
        
        # Verify the DAO method was called with UUID object
        mock_transcription_dao.update_transcription_name.assert_called_once()
        call_args = mock_transcription_dao.update_transcription_name.call_args[0]
        assert isinstance(call_args[0], str)  # The service should pass the string as-is
        assert call_args[1] == new_name

    def test_update_transcription_notes_with_string_uuid(self, transcription_service, mock_transcription_dao):
        """Test updating transcription notes with string UUID (should be converted to UUID)"""
        transcription_id_str = str(uuid4())
        new_notes = "Updated notes"
        
        # Call the service method
        transcription_service.update_transcription_notes(transcription_id_str, new_notes)
        
        # Verify the DAO method was called with UUID object
        mock_transcription_dao.update_transcription_notes.assert_called_once()
        call_args = mock_transcription_dao.update_transcription_notes.call_args[0]
        assert isinstance(call_args[0], str)  # The service should pass the string as-is
        assert call_args[1] == new_notes

    def test_update_transcription_name_multiple_calls(self, transcription_service, mock_transcription_dao):
        """Test multiple calls to update transcription name"""
        transcription_id = uuid4()
        
        # Make multiple calls
        transcription_service.update_transcription_name(transcription_id, "Name 1")
        transcription_service.update_transcription_name(transcription_id, "Name 2")
        transcription_service.update_transcription_name(transcription_id, "Name 3")
        
        # Verify all calls were made
        assert mock_transcription_dao.update_transcription_name.call_count == 3
        
        # Verify the last call has the correct parameters
        last_call = mock_transcription_dao.update_transcription_name.call_args_list[-1]
        assert last_call[0] == (transcription_id, "Name 3")

    def test_update_transcription_notes_multiple_calls(self, transcription_service, mock_transcription_dao):
        """Test multiple calls to update transcription notes"""
        transcription_id = uuid4()
        
        # Make multiple calls
        transcription_service.update_transcription_notes(transcription_id, "Notes 1")
        transcription_service.update_transcription_notes(transcription_id, "Notes 2")
        transcription_service.update_transcription_notes(transcription_id, "Notes 3")
        
        # Verify all calls were made
        assert mock_transcription_dao.update_transcription_notes.call_count == 3
        
        # Verify the last call has the correct parameters
        last_call = mock_transcription_dao.update_transcription_notes.call_args_list[-1]
        assert last_call[0] == (transcription_id, "Notes 3")

    def test_update_transcription_name_with_unicode(self, transcription_service, mock_transcription_dao):
        """Test updating transcription name with unicode characters"""
        transcription_id = uuid4()
        unicode_name = "Transcription avec des caractères spéciaux: ñáéíóú"
        
        # Call the service method
        transcription_service.update_transcription_name(transcription_id, unicode_name)
        
        # Verify the DAO method was called with unicode string
        mock_transcription_dao.update_transcription_name.assert_called_once_with(transcription_id, unicode_name)

    def test_update_transcription_notes_with_unicode(self, transcription_service, mock_transcription_dao):
        """Test updating transcription notes with unicode characters"""
        transcription_id = uuid4()
        unicode_notes = "Notes avec des caractères spéciaux: ñáéíóú et émojis 🎵🎤"
        
        # Call the service method
        transcription_service.update_transcription_notes(transcription_id, unicode_notes)
        
        # Verify the DAO method was called with unicode string
        mock_transcription_dao.update_transcription_notes.assert_called_once_with(transcription_id, unicode_notes)


class TestInsertSegmentsTransaction:
    segments = [Segment(0, 100, "one"), Segment(100, 200, "two")]

    def test_writes_all_segments_in_one_transaction(
        self, transcription_service, mock_transcription_segment_dao
    ):
        db = mock_transcription_segment_dao.db

        transcription_service.update_transcription_as_completed(uuid4(), self.segments)

        assert mock_transcription_segment_dao.insert.call_count == 2
        db.transaction.assert_called_once()
        db.commit.assert_called_once()
        db.rollback.assert_not_called()

    def test_rolls_back_when_an_insert_fails(
        self, transcription_service, mock_transcription_segment_dao
    ):
        db = mock_transcription_segment_dao.db
        mock_transcription_segment_dao.insert.side_effect = [None, Exception("disk full")]

        with pytest.raises(Exception, match="disk full"):
            transcription_service.update_transcription_as_completed(uuid4(), self.segments)

        db.rollback.assert_called_once()
        db.commit.assert_not_called()

    def test_raises_when_the_commit_fails(
        self, transcription_service, mock_transcription_segment_dao
    ):
        db = mock_transcription_segment_dao.db
        db.commit.return_value = False
        db.lastError.return_value.text.return_value = "database is locked"

        with pytest.raises(Exception, match="database is locked"):
            transcription_service.update_transcription_as_completed(uuid4(), self.segments)

        db.rollback.assert_called_once()

    def test_raises_without_writing_when_the_transaction_cannot_start(
        self, transcription_service, mock_transcription_segment_dao
    ):
        db = mock_transcription_segment_dao.db
        db.transaction.return_value = False
        db.lastError.return_value.text.return_value = "database is locked"

        with pytest.raises(Exception, match="database is locked"):
            transcription_service.update_transcription_as_completed(uuid4(), self.segments)

        mock_transcription_segment_dao.insert.assert_not_called()
        db.commit.assert_not_called()


class TestInsertSegmentsTransactionWithDatabase:
    unserializable = Segment(100, 200, "bad", metadata=[{"x": object()}])

    @pytest.fixture
    def service(self, db):
        return TranscriptionService(TranscriptionDAO(db), TranscriptionSegmentDAO(db))

    @pytest.fixture
    def transcription_id(self, service):
        transcription_id = uuid4()
        service.transcription_dao.insert(
            Transcription(
                id=str(transcription_id),
                file="/path/to/test.mp3",
                status="in_progress",
                time_queued="2023-01-01T00:00:00",
                task="TRANSCRIBE",
                model_type="WHISPER",
            )
        )
        return transcription_id

    def test_failed_replace_keeps_the_old_segments(self, service, transcription_id):
        service.update_transcription_as_completed(
            transcription_id, [Segment(0, 100, "old")]
        )

        with pytest.raises(TypeError):
            service.replace_transcription_segments(
                transcription_id, [Segment(0, 100, "new"), self.unserializable]
            )

        segments = service.get_transcription_segments(transcription_id)
        assert [segment.text for segment in segments] == ["old"]

    @pytest.mark.parametrize("new_status", ["completed", "skipped"])
    def test_restarted_skipped_transcription_has_only_the_new_segments(
        self, service, transcription_id, new_status
    ):
        save_result = {
            "completed": service.update_transcription_as_completed,
            "skipped": service.update_transcription_as_skipped,
        }[new_status]
        service.update_transcription_as_skipped(
            transcription_id, [Segment(0, 100, "old")]
        )

        service.reset_transcription_for_restart(transcription_id)
        save_result(transcription_id, [Segment(0, 100, "new")])

        segments = service.get_transcription_segments(transcription_id)
        assert [segment.text for segment in segments] == ["new"]
        assert service.get_transcription(transcription_id).status == new_status

    def test_failed_completion_leaves_status_and_segments_unchanged(
        self, service, transcription_id
    ):
        with pytest.raises(TypeError):
            service.update_transcription_as_completed(
                transcription_id, [Segment(0, 100, "one"), self.unserializable]
            )

        assert service.get_transcription_segments(transcription_id) == []
        assert service.transcription_dao.find_by_id(str(transcription_id)).status == "in_progress"


class TestCopyTranscriptionWithSegments:
    segments = [Segment(0, 100, "one"), Segment(100, 200, "two")]

    def test_copies_completes_and_inserts_in_one_transaction(
        self, transcription_service, mock_transcription_dao, mock_transcription_segment_dao
    ):
        db = mock_transcription_segment_dao.db
        new_id = uuid4()
        mock_transcription_dao.copy_transcription.return_value = new_id
        original_id = uuid4()

        result = transcription_service.copy_transcription_with_segments(
            original_id, self.segments
        )

        assert result == new_id
        mock_transcription_dao.copy_transcription.assert_called_once_with(original_id)
        mock_transcription_dao.update_transcription_as_completed.assert_called_once_with(new_id)
        assert mock_transcription_segment_dao.insert.call_count == 2
        inserted = mock_transcription_segment_dao.insert.call_args_list[0][0][0]
        assert inserted.transcription_id == str(new_id)
        db.transaction.assert_called_once()
        db.commit.assert_called_once()
        db.rollback.assert_not_called()

    def test_rolls_back_the_copy_when_an_insert_fails(
        self, transcription_service, mock_transcription_dao, mock_transcription_segment_dao
    ):
        db = mock_transcription_segment_dao.db
        mock_transcription_dao.copy_transcription.return_value = uuid4()
        mock_transcription_segment_dao.insert.side_effect = [None, Exception("disk full")]

        with pytest.raises(Exception, match="disk full"):
            transcription_service.copy_transcription_with_segments(uuid4(), self.segments)

        mock_transcription_dao.copy_transcription.assert_called_once()
        db.rollback.assert_called_once()
        db.commit.assert_not_called()


class TestCopyTranscriptionWithSegmentsWithDatabase:
    unserializable = Segment(100, 200, "bad", metadata=[{"x": object()}])

    @pytest.fixture
    def service(self, db):
        return TranscriptionService(TranscriptionDAO(db), TranscriptionSegmentDAO(db))

    @pytest.fixture
    def original_id(self, service):
        original_id = uuid4()
        service.transcription_dao.insert(
            Transcription(
                id=str(original_id),
                file="/path/to/test.mp3",
                status="completed",
                time_queued="2023-01-01T00:00:00",
                task="TRANSCRIBE",
                model_type="WHISPER",
            )
        )
        service.replace_transcription_segments(original_id, [Segment(0, 100, "original")])
        return original_id

    def test_creates_a_completed_copy_with_the_segments(self, service, original_id):
        new_id = service.copy_transcription_with_segments(
            original_id, [Segment(0, 50, "new one"), Segment(50, 100, "new two")]
        )

        copy = service.transcription_dao.find_by_id(str(new_id))
        assert copy.status == "completed"
        assert [s.text for s in service.get_transcription_segments(new_id)] == [
            "new one",
            "new two",
        ]
        # The original is left as it was
        assert [s.text for s in service.get_transcription_segments(original_id)] == [
            "original"
        ]

    def test_failed_save_leaves_no_empty_copy_behind(self, service, original_id):
        with pytest.raises(TypeError):
            service.copy_transcription_with_segments(
                original_id, [Segment(0, 100, "new"), self.unserializable]
            )

        assert all_transcription_ids(service.transcription_dao) == [str(original_id)]
        assert [s.text for s in service.get_transcription_segments(original_id)] == [
            "original"
        ]


class TestTranscriptionServiceMetadata:
    def test_copy_transcription_copies_metadata(
        self, transcription_service, mock_transcription_dao, metadata_dir
    ):
        source_id, copy_id = uuid4(), uuid4()
        mock_transcription_dao.copy_transcription.return_value = copy_id
        metadata_cache.save_metadata(source_id, "whisper_cpp", {"result": 1})

        assert transcription_service.copy_transcription(source_id) == copy_id

        assert metadata_cache.load_metadata(copy_id, "whisper_cpp") == {"result": 1}

    def test_copy_transcription_with_segments_copies_metadata(
        self, transcription_service, mock_transcription_dao, metadata_dir
    ):
        source_id, copy_id = uuid4(), uuid4()
        mock_transcription_dao.copy_transcription.return_value = copy_id
        metadata_cache.save_metadata(source_id, "faster_whisper", {"result": 1})

        with patch("buzz.db.service.transcription_service.transaction"):
            transcription_service.copy_transcription_with_segments(
                source_id, [Segment(0, 100, "Hello")]
            )

        assert metadata_cache.load_metadata(copy_id, "faster_whisper") == {"result": 1}

    def test_failed_copy_copies_no_metadata(
        self, transcription_service, mock_transcription_segment_dao, mock_transcription_dao,
        metadata_dir,
    ):
        source_id, copy_id = uuid4(), uuid4()
        mock_transcription_dao.copy_transcription.return_value = copy_id
        mock_transcription_segment_dao.insert.side_effect = Exception("disk full")
        metadata_cache.save_metadata(source_id, "faster_whisper", {"result": 1})

        with patch("buzz.db.service.transcription_service.transaction"), pytest.raises(
            Exception, match="disk full"
        ):
            transcription_service.copy_transcription_with_segments(
                source_id, [Segment(0, 100, "Hello")]
            )

        assert metadata_cache.list_metadata(copy_id) == []

    def test_restart_clears_metadata_of_the_earlier_run(
        self, transcription_service, metadata_dir
    ):
        transcription_id = uuid4()
        metadata_cache.save_metadata(transcription_id, "whisper_cpp", {"run": 1})

        transcription_service.reset_transcription_for_restart(transcription_id)

        assert metadata_cache.list_metadata(transcription_id) == []

    def test_delete_transcription_metadata(self, transcription_service, metadata_dir):
        transcription_id = uuid4()
        metadata_cache.save_metadata(transcription_id, "whisper_cpp", {"run": 1})

        transcription_service.delete_transcription_metadata(transcription_id)

        assert metadata_cache.list_metadata(transcription_id) == []

    def test_is_transcription_deleted(self, transcription_service, mock_transcription_dao):
        mock_transcription_dao.find_by_id.return_value = None
        assert transcription_service.is_transcription_deleted(uuid4()) is True

        mock_transcription_dao.find_by_id.return_value = Mock()
        assert transcription_service.is_transcription_deleted(uuid4()) is False
