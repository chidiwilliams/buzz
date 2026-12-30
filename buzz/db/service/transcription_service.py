import json
from typing import List
from uuid import UUID

from buzz import metadata_cache
from buzz.db.dao.dao import transaction
from buzz.db.dao.transcription_dao import TranscriptionDAO, resolve_plugin_options
from buzz.db.dao.transcription_segment_dao import TranscriptionSegmentDAO
from buzz.db.entity.transcription_segment import TranscriptionSegment
from buzz.model_loader import ModelType
from buzz.transcriber.transcriber import FileTranscriptionTask, Segment


class TranscriptionService:
    def __init__(
        self,
        transcription_dao: TranscriptionDAO,
        transcription_segment_dao: TranscriptionSegmentDAO,
    ):
        self.transcription_dao = transcription_dao
        self.transcription_segment_dao = transcription_segment_dao

    def get_transcription(self, id: UUID):
        """The transcription's record, or None if it no longer exists."""
        return self.transcription_dao.find_by_id(str(id))

    def create_transcription(self, task):
        if task.transcription_options.model.model_type == ModelType.PLUGIN:
            # Fix the option values now, so the task runs with the ones saved
            # in history even if preferences change before it starts, such as
            # while Folder Watch waits for a file to finish copying.
            task.transcription_options.plugin_options = resolve_plugin_options(task)
        self.transcription_dao.create_transcription(task)

    def copy_transcription(self, id: UUID) -> UUID:
        new_id = self.transcription_dao.copy_transcription(id)
        metadata_cache.copy_metadata(id, new_id)
        return new_id

    def is_transcription_queued(self, id: UUID) -> bool:
        transcription = self.transcription_dao.find_by_id(str(id))
        return (
            transcription is not None
            and transcription.status == FileTranscriptionTask.Status.QUEUED.value
        )

    def is_transcription_deleted(self, id: UUID) -> bool:
        return self.transcription_dao.find_by_id(str(id)) is None

    def delete_transcription_metadata(self, id: UUID):
        """Delete the metadata cache of a transcription, see buzz.metadata_cache."""
        metadata_cache.delete_metadata(id)

    def is_transcription_deleted_or_canceled(self, id: UUID) -> bool:
        transcription = self.transcription_dao.find_by_id(str(id))
        return (
            transcription is None
            or transcription.status == FileTranscriptionTask.Status.CANCELED.value
        )

    def update_transcription_as_started(self, id: UUID):
        self.transcription_dao.update_transcription_as_started(id)

    def update_transcription_as_failed(self, id: UUID, error: str):
        self.transcription_dao.update_transcription_as_failed(id, error)

    def update_transcription_as_canceled(self, id: UUID):
        self.transcription_dao.update_transcription_as_canceled(id)

    def update_transcription_progress(self, id: UUID, progress: float):
        self.transcription_dao.update_transcription_progress(id, progress)

    def update_transcription_as_completed(self, id: UUID, segments: List[Segment]):
        with self._transaction():
            self.transcription_dao.update_transcription_as_completed(id)
            self._insert_segments(id, segments)

    def copy_transcription_with_segments(
        self, id: UUID, segments: List[Segment]
    ) -> UUID:
        """Copy a transcription and save segments as the copy's completed
        transcript in one transaction, so a failed save leaves no empty copy."""
        with self._transaction():
            new_id = self.transcription_dao.copy_transcription(id)
            self.transcription_dao.update_transcription_as_completed(new_id)
            self._insert_segments(new_id, segments)
        metadata_cache.copy_metadata(id, new_id)
        return new_id

    def _transaction(self):
        return transaction(self.transcription_segment_dao.db)

    def _insert_segments(self, id: UUID, segments: List[Segment]):
        # Call inside _transaction(): without one each insert waits for its own
        # write to disk, which freezes the window for seconds on long transcripts
        for segment in segments:
            self.transcription_segment_dao.insert(
                TranscriptionSegment(
                    start_time=segment.start,
                    end_time=segment.end,
                    text=segment.text,
                    translation=segment.translation,
                    transcription_id=str(id),
                    speaker=segment.speaker,
                    metadata=json.dumps(segment.metadata, ensure_ascii=False),
                )
            )

    def update_transcription_file_and_name(self, id: UUID, file_path: str, name: str | None = None):
        self.transcription_dao.update_transcription_file_and_name(id, file_path, name)

    def update_transcription_name(self, id: UUID, name: str):
        self.transcription_dao.update_transcription_name(id, name)

    def update_transcription_notes(self, id: UUID, notes: str):
        self.transcription_dao.update_transcription_notes(id, notes)

    def update_transcription_language(self, id: UUID, language: str):
        self.transcription_dao.update_transcription_language(id, language)

    def update_transcription_as_skipped(self, id: UUID, segments: List[Segment]):
        with self._transaction():
            self.transcription_dao.update_transcription_as_skipped(id)
            self._insert_segments(id, segments)

    def find_completed_transcription_by_filename(self, filename: str):
        return self.transcription_dao.find_completed_transcription_by_filename(filename)

    def find_completed_transcription_by_url(self, url: str):
        return self.transcription_dao.find_completed_transcription_by_url(url)

    def reset_transcription_for_restart(self, id: UUID):
        with self._transaction():
            self.transcription_dao.reset_transcription_for_restart(id)
            # A skipped transcription already has segments, and saving the
            # result of the new run would add to them
            self.transcription_segment_dao.delete_segments(id)
        # The new run saves its own metadata, which may come from another engine
        metadata_cache.delete_metadata(id)

    def replace_transcription_segments(self, id: UUID, segments: List[Segment]):
        with self._transaction():
            self.transcription_segment_dao.delete_segments(id)
            self._insert_segments(id, segments)

    def get_transcription_segments(self, transcription_id: UUID):
        return self.transcription_segment_dao.get_segments(transcription_id)

    def update_segment_translation(self, segment_id: int, translation: str):
        return self.transcription_segment_dao.update_segment_translation(segment_id, translation)

    def update_segment_speaker(self, segment_id: int, speaker: str):
        return self.transcription_segment_dao.update_segment_speaker(
            segment_id, speaker
        )
