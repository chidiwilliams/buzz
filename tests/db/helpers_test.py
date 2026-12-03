import json
import os
import sqlite3

from buzz.cache import TasksCache
from buzz.db import helpers
from buzz.db.helpers import (
    copy_transcriptions_from_json_to_sqlite,
    run_sqlite_migrations,
)
from buzz.transcriber.transcriber import (
    FileTranscriptionOptions,
    FileTranscriptionTask,
    TranscriptionOptions,
)


def test_tasks_from_json_cache_are_imported_only_once(tmp_path, monkeypatch):
    cache = TasksCache(cache_dir=str(tmp_path / "cache"))
    task = FileTranscriptionTask(
        file_path="1.mp3",
        transcription_options=TranscriptionOptions(),
        file_transcription_options=FileTranscriptionOptions(file_paths=["1.mp3"]),
        model_path="",
        status=FileTranscriptionTask.Status.COMPLETED,
    )
    cache.save([task])
    # Buzz wrote this cache before tasks had a uid
    task_path = cache.get_task_path(task_id=task.id)
    with open(task_path) as file:
        task_json = json.load(file)
    del task_json["uid"]
    with open(task_path, "w") as file:
        json.dump(task_json, file)

    monkeypatch.setattr(helpers, "TasksCache", lambda: cache)

    for _ in range(2):
        connection = sqlite3.connect(tmp_path / "buzz.sqlite", isolation_level=None)
        run_sqlite_migrations(connection)
        copy_transcriptions_from_json_to_sqlite(connection)
        connection.close()

    connection = sqlite3.connect(tmp_path / "buzz.sqlite")
    files = connection.execute("SELECT file FROM transcription").fetchall()
    connection.close()

    assert files == [("1.mp3",)]
    assert not os.path.exists(cache.tasks_list_file_path)
