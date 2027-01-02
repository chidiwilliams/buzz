import json
from dataclasses import dataclass

from buzz.db.entity.entity import Entity
from buzz.transcriber.transcriber import Segment


@dataclass
class TranscriptionSegment(Entity):
    start_time: int
    end_time: int
    text: str
    translation: str
    transcription_id: str
    speaker: str = ""
    id: int = -1
    metadata: str = "[]"

    def to_segment(self) -> Segment:
        """This row as a ``Segment``, with every field transcribers and plugins
        can set. Use it instead of copying fields one by one, so none is lost."""
        try:
            metadata = json.loads(self.metadata or "[]")
        except ValueError:
            metadata = []
        return Segment(
            start=self.start_time,
            end=self.end_time,
            text=self.text or "",
            translation=self.translation or "",
            speaker=self.speaker or "",
            metadata=metadata if isinstance(metadata, list) else [],
        )
