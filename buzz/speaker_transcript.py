from dataclasses import dataclass

from buzz.transcriber.transcriber import Segment, strip_segment_text


SPEAKER_COLORS = (
    "#1976D2",
    "#C62828",
    "#2E7D32",
    "#6A1B9A",
    "#EF6C00",
    "#00838F",
    "#AD1457",
    "#5D4037",
    "#455A64",
    "#558B2F",
    "#283593",
    "#9E6C00",
)


@dataclass
class SpeakerGroup:
    speaker: str
    text: str
    start_time: int
    end_time: int


def segment_speakers(segments) -> list[str]:
    """The speaker of each segment, "" if it has none."""
    return [(getattr(segment, "speaker", "") or "").strip() for segment in segments]


def regrouped_segments(result, speakers: list[str]) -> list[Segment]:
    """Turn a transcript regrouped by stable-ts back into segments.

    Each word of ``result`` has its index in ``speakers`` as its token, and no
    segment has words of two speakers.
    """
    has_speakers = any(speakers)
    return [
        Segment(
            start=round(segment.start * 1000),
            end=round(segment.end * 1000),
            text=segment.text,
            speaker=speakers[segment.tokens[0]] if has_speakers else "",
        )
        for segment in result.segments
    ]


def group_speaker_segments(
    segments,
    paragraph_split_time: int = 2000,
    separator: str = " ",
) -> tuple[list[SpeakerGroup], list[str]]:
    """Group adjacent segments exactly as the Speakers view displays them."""
    groups: list[SpeakerGroup] = []
    speaker_order: list[str] = []

    for segment in segments:
        speaker = (segment.speaker or "").strip()
        text = strip_segment_text(segment.text or "", separator)
        if speaker and speaker not in speaker_order:
            speaker_order.append(speaker)

        if groups and groups[-1].speaker == speaker:
            if text:
                if groups[-1].text:
                    joiner = (
                        "\n"
                        if segment.start_time - groups[-1].end_time
                        >= paragraph_split_time
                        else separator
                    )
                    groups[-1].text += joiner + text
                else:
                    groups[-1].text = text
            groups[-1].end_time = segment.end_time
        else:
            groups.append(
                SpeakerGroup(
                    speaker=speaker,
                    text=text,
                    start_time=segment.start_time,
                    end_time=segment.end_time,
                )
            )

    return groups, speaker_order
