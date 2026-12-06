"""File transcription with a transcription engine provided by a plugin."""

import logging
import threading
from typing import List, Optional

from PyQt6.QtCore import QObject

from buzz.transcriber.file_transcriber import FileTranscriber
from buzz.transcriber.transcriber import FileTranscriptionTask, Segment

CANCELED_MESSAGE = "Transcription canceled"


class PluginFileTranscriber(FileTranscriber):
    """Runs ``TranscriptionEngine.transcribe_file`` on the transcriber thread.

    The engine runs in Buzz's process (plugin code cannot be sent to a
    subprocess), so cancellation is cooperative: ``stop()`` makes
    ``request.is_canceled()`` return True and the result is discarded.
    """

    def __init__(self, task: FileTranscriptionTask, parent: Optional[QObject] = None):
        super().__init__(task, parent)
        self._canceled = threading.Event()

    def transcribe(self) -> List[Segment]:
        from buzz.plugins import engines

        task = self.transcription_task
        model = task.transcription_options.model
        registered = model.plugin_engine()
        if registered is None:
            raise Exception(engines.engine_unavailable_message(model.plugin_engine_id))

        last_percent = -1

        def progress(fraction: float) -> None:
            nonlocal last_percent
            try:
                percent = int(max(0.0, min(1.0, float(fraction))) * 100)
            except (TypeError, ValueError):
                return
            if percent != last_percent:
                last_percent = percent
                self.progress.emit((percent, 100))

        request = engines.build_request(
            registered,
            task.transcription_options,
            task.model_path,
            file_path=task.file_path,
            transcription_id=task.uid,
            task_info=task,
            progress=progress,
            is_canceled=self._canceled.is_set,
        )

        logging.debug(
            "Starting plugin transcription, engine = %s, model = %s, language = %s",
            registered.key,
            request.model_id,
            request.language,
        )

        segments = registered.engine.transcribe_file(request, registered.context())

        if self._canceled.is_set():
            # on_task_error marks errors that mention cancellation as canceled.
            raise Exception(CANCELED_MESSAGE)

        result = []
        for segment in segments or []:
            if not isinstance(segment, Segment):
                raise TypeError(
                    f"Engine '{registered.key}' returned {type(segment).__name__}, "
                    "expected Segment"
                )
            result.append(segment)
        return result

    def stop(self):
        self._canceled.set()
        super().stop()
