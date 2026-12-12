import json
import uuid
from datetime import datetime
from uuid import UUID

from PyQt6.QtSql import QSqlDatabase

from buzz.db.dao.dao import DAO
from buzz.db.entity.transcription import Transcription
from buzz.model_loader import ModelType
from buzz.transcriber.transcriber import FileTranscriptionTask


def _plugin_options(task: FileTranscriptionTask) -> dict:
    """The engine option values the task runs with, for restarting it later.

    Tasks from folder watch carry no values, as the engine uses the ones
    remembered for it; resolve them now.
    """
    options = task.transcription_options
    registered = options.model.plugin_engine()
    if registered is None:
        return dict(options.plugin_options or {})
    from buzz.plugins import engines

    return engines.resolve_options(
        registered, options.model.plugin_model_id or "", options.plugin_options
    )


class TranscriptionDAO(DAO[Transcription]):
    entity = Transcription

    def __init__(self, db: QSqlDatabase):
        super().__init__("transcription", db)

    def create_transcription(self, task: FileTranscriptionTask):
        query = self._create_query()
        query.prepare(
            """
            INSERT INTO transcription (
                id,
                export_formats,
                file,
                output_folder,
                language,
                model_type,
                source,
                status,
                task,
                time_queued,
                url,
                whisper_model_size,
                hugging_face_model_id,
                word_level_timings,
                extract_speech,
                name,
                notes,
                plugin_engine_id,
                plugin_model_id,
                plugin_options
            ) VALUES (
                :id,
                :export_formats,
                :file,
                :output_folder,
                :language,
                :model_type,
                :source,
                :status,
                :task,
                :time_queued,
                :url,
                :whisper_model_size,
                :hugging_face_model_id,
                :word_level_timings,
                :extract_speech,
                :name,
                :notes,
                :plugin_engine_id,
                :plugin_model_id,
                :plugin_options
            )
            """
        )
        query.bindValue(":id", str(task.uid))
        query.bindValue(
            ":export_formats",
            ", ".join(
                [
                    output_format.value
                    for output_format in task.file_transcription_options.output_formats
                ]
            ),
        )
        query.bindValue(":file", task.file_path)
        query.bindValue(":output_folder", task.output_directory)
        query.bindValue(":language", task.transcription_options.language)
        query.bindValue(
            ":model_type", task.transcription_options.model.model_type.value
        )
        query.bindValue(":source", task.source.value)
        query.bindValue(":status", FileTranscriptionTask.Status.QUEUED.value)
        query.bindValue(":task", task.transcription_options.task.value)
        query.bindValue(":time_queued", datetime.now().isoformat())
        query.bindValue(":url", task.url)
        query.bindValue(
            ":whisper_model_size",
            task.transcription_options.model.whisper_model_size.value
            if task.transcription_options.model.whisper_model_size
            and task.transcription_options.model.model_type != ModelType.PLUGIN
            else None,
        )
        query.bindValue(
            ":hugging_face_model_id",
            task.transcription_options.model.hugging_face_model_id
            if task.transcription_options.model.hugging_face_model_id
            else None,
        )
        query.bindValue(
            ":word_level_timings",
            task.transcription_options.word_level_timings
        )
        query.bindValue(
            ":extract_speech",
            task.transcription_options.extract_speech
        )
        query.bindValue(":name", None)  # name is not available in FileTranscriptionTask
        query.bindValue(":notes", None)  # notes is not available in FileTranscriptionTask
        model = task.transcription_options.model
        is_plugin = model.model_type == ModelType.PLUGIN
        query.bindValue(
            ":plugin_engine_id", model.plugin_engine_id if is_plugin else None
        )
        query.bindValue(
            ":plugin_model_id", model.plugin_model_id if is_plugin else None
        )
        plugin_options = None
        plugin_options_json = None
        if is_plugin:
            plugin_options = _plugin_options(task)
            plugin_options_json = json.dumps(plugin_options, default=str)
        query.bindValue(":plugin_options", plugin_options_json)
        if not query.exec():
            raise Exception(query.lastError().text())
        if plugin_options is not None:
            # Run the task with the same option values saved in history.
            task.transcription_options.plugin_options = plugin_options

    def copy_transcription(self, id: UUID) -> UUID:
        query = self._create_query()
        query.prepare("SELECT * FROM transcription WHERE id = :id")
        query.bindValue(":id", str(id))
        if not query.exec():
            raise Exception(query.lastError().text())
        if not query.next():
            raise Exception("Transcription not found")

        transcription_data = {field.name: query.value(field.name) for field in
                              self.entity.__dataclass_fields__.values()}

        new_id = uuid.uuid4()
        transcription_data["id"] = str(new_id)
        transcription_data["time_queued"] = datetime.now().isoformat()
        transcription_data["status"] = FileTranscriptionTask.Status.QUEUED.value

        query.prepare(
            """
            INSERT INTO transcription (
                id,
                export_formats,
                file,
                output_folder,
                language,
                model_type,
                source,
                status,
                task,
                time_queued,
                url,
                whisper_model_size,
                hugging_face_model_id,
                word_level_timings,
                extract_speech,
                name,
                notes,
                plugin_engine_id,
                plugin_model_id,
                plugin_options
            ) VALUES (
                :id,
                :export_formats,
                :file,
                :output_folder,
                :language,
                :model_type,
                :source,
                :status,
                :task,
                :time_queued,
                :url,
                :whisper_model_size,
                :hugging_face_model_id,
                :word_level_timings,
                :extract_speech,
                :name,
                :notes,
                :plugin_engine_id,
                :plugin_model_id,
                :plugin_options
            )
            """
        )
        for key, value in transcription_data.items():
            query.bindValue(f":{key}", value)
        if not query.exec():
            raise Exception(query.lastError().text())

        return new_id

    def update_transcription_as_started(self, id: UUID):
        query = self._create_query()
        query.prepare(
            """
            UPDATE transcription
            SET status = :status, time_started = :time_started
            WHERE id = :id
        """
        )

        query.bindValue(":id", str(id))
        query.bindValue(":status", FileTranscriptionTask.Status.IN_PROGRESS.value)
        query.bindValue(":time_started", datetime.now().isoformat())
        if not query.exec():
            raise Exception(query.lastError().text())

    def update_transcription_as_failed(self, id: UUID, error: str):
        query = self._create_query()
        query.prepare(
            """
            UPDATE transcription
            SET status = :status, time_ended = :time_ended, error_message = :error_message
            WHERE id = :id
        """
        )

        query.bindValue(":id", str(id))
        query.bindValue(":status", FileTranscriptionTask.Status.FAILED.value)
        query.bindValue(":time_ended", datetime.now().isoformat())
        query.bindValue(":error_message", error)
        if not query.exec():
            raise Exception(query.lastError().text())

    def update_transcription_as_canceled(self, id: UUID):
        query = self._create_query()
        query.prepare(
            """
            UPDATE transcription
            SET status = :status, time_ended = :time_ended
            WHERE id = :id
        """
        )

        query.bindValue(":id", str(id))
        query.bindValue(":status", FileTranscriptionTask.Status.CANCELED.value)
        query.bindValue(":time_ended", datetime.now().isoformat())
        if not query.exec():
            raise Exception(query.lastError().text())

    def update_transcription_progress(self, id: UUID, progress: float):
        query = self._create_query()
        query.prepare(
            """
            UPDATE transcription
            SET status = :status, progress = :progress
            WHERE id = :id
        """
        )

        query.bindValue(":id", str(id))
        query.bindValue(":status", FileTranscriptionTask.Status.IN_PROGRESS.value)
        query.bindValue(":progress", progress)
        if not query.exec():
            raise Exception(query.lastError().text())

    def update_transcription_as_completed(self, id: UUID):
        query = self._create_query()
        query.prepare(
            """
            UPDATE transcription
            SET status = :status, time_ended = :time_ended
            WHERE id = :id
        """
        )

        query.bindValue(":id", str(id))
        query.bindValue(":status", FileTranscriptionTask.Status.COMPLETED.value)
        query.bindValue(":time_ended", datetime.now().isoformat())
        if not query.exec():
            raise Exception(query.lastError().text())

    def update_transcription_file_and_name(self, id: UUID, file_path: str, name: str | None = None):
        query = self._create_query()
        query.prepare(
            """
            UPDATE transcription
            SET file = :file, name = COALESCE(:name, name)
            WHERE id = :id
        """
        )

        query.bindValue(":id", str(id))
        query.bindValue(":file", file_path)
        query.bindValue(":name", name)
        if not query.exec():
            raise Exception(query.lastError().text())

    def update_transcription_name(self, id: UUID, name: str):
        query = self._create_query()
        query.prepare(
            """
            UPDATE transcription
            SET name = :name
            WHERE id = :id
        """
        )

        query.bindValue(":id", str(id))
        query.bindValue(":name", name)
        if not query.exec():
            raise Exception(query.lastError().text())
        if query.numRowsAffected() == 0:
            raise Exception("Transcription not found")

    def update_transcription_language(self, id: UUID, language: str):
        query = self._create_query()
        query.prepare(
            """
            UPDATE transcription
            SET language = :language
            WHERE id = :id
        """
        )

        query.bindValue(":id", str(id))
        query.bindValue(":language", language)
        if not query.exec():
            raise Exception(query.lastError().text())
        if query.numRowsAffected() == 0:
            raise Exception("Transcription not found")

    def update_transcription_notes(self, id: UUID, notes: str):
        query = self._create_query()
        query.prepare(
            """
            UPDATE transcription
            SET notes = :notes
            WHERE id = :id
        """
        )

        query.bindValue(":id", str(id))
        query.bindValue(":notes", notes)
        if not query.exec():
            raise Exception(query.lastError().text())
        if query.numRowsAffected() == 0:
            raise Exception("Transcription not found")

    def update_transcription_as_skipped(self, id: UUID):
        query = self._create_query()
        query.prepare(
            """
            UPDATE transcription
            SET status = :status, time_ended = :time_ended
            WHERE id = :id
        """
        )

        query.bindValue(":id", str(id))
        query.bindValue(":status", FileTranscriptionTask.Status.SKIPPED.value)
        query.bindValue(":time_ended", datetime.now().isoformat())
        if not query.exec():
            raise Exception(query.lastError().text())

    def find_completed_transcription_by_filename(self, filename: str):
        # Match the name literally, "%" and "_" are LIKE wildcards. Paths joined
        # with os.path.join on Windows have a backslash before the name.
        # Leave out URL imports, they are looked up by URL. Their file is the
        # download, always saved as "audio.wav", so it would match unrelated
        # files. copy_transcription stores "" rather than NULL in url.
        escaped = filename.replace("!", "!!").replace("%", "!%").replace("_", "!_")
        query = self._create_query()
        query.prepare(
            """
            SELECT id FROM transcription
            WHERE (
                file LIKE :slash_pattern ESCAPE '!'
                OR file LIKE :backslash_pattern ESCAPE '!'
                OR file = :exact
            ) AND status = 'completed' AND COALESCE(url, '') = ''
            ORDER BY time_ended DESC LIMIT 1
        """
        )
        query.bindValue(":slash_pattern", f"%/{escaped}")
        query.bindValue(":backslash_pattern", f"%\\{escaped}")
        query.bindValue(":exact", filename)
        if not query.exec():
            raise Exception(query.lastError().text())
        if query.next():
            return query.value("id")
        return None

    def find_completed_transcription_by_url(self, url: str):
        query = self._create_query()
        query.prepare(
            """
            SELECT id FROM transcription
            WHERE url = :url AND status = 'completed'
            ORDER BY time_ended DESC LIMIT 1
        """
        )
        query.bindValue(":url", url)
        if not query.exec():
            raise Exception(query.lastError().text())
        if query.next():
            return query.value("id")
        return None

    def reset_transcription_for_restart(self, id: UUID):
        """Reset a transcription to queued status for restart"""
        query = self._create_query()
        query.prepare(
            """
            UPDATE transcription
            SET status = :status, progress = :progress, time_started = NULL, time_ended = NULL, error_message = NULL
            WHERE id = :id
        """
        )

        query.bindValue(":id", str(id))
        query.bindValue(":status", FileTranscriptionTask.Status.QUEUED.value)
        query.bindValue(":progress", 0.0)
        if not query.exec():
            raise Exception(query.lastError().text())
        if query.numRowsAffected() == 0:
            raise Exception("Transcription not found")
