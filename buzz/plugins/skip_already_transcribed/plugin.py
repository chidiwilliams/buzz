import codecs
import glob
import io
import logging
import os
import re
from pathlib import Path
from typing import List, Optional

from buzz.plugins.base import (
    BuzzPlugin,
    ConfigField,
    ConfigFieldType,
    PluginContext,
    PluginMetadata,
    plugin_gettext,
)

_ = plugin_gettext(__file__)

logger = logging.getLogger(__name__)

_CUE_ARROW = r"[ \t]+-->[ \t]+"


class SkipAlreadyTranscribedPlugin(BuzzPlugin):
    metadata = PluginMetadata(
        id="skip_already_transcribed",
        name=_("Skip Already Transcribed"),
        description=_(
            "Skip transcription if results already exist on disk or in the database"
        ),
        config_fields=[
            ConfigField(
                key="check_result_files",
                label=_("Check for existing result files"),
                type=ConfigFieldType.BOOL,
                default=True,
                description=_(
                    "Skip if a .txt, .srt, or .vtt file matching the audio filename is found next to it"
                ),
            ),
            ConfigField(
                key="check_database",
                label=_("Check in transcription database"),
                type=ConfigFieldType.BOOL,
                default=False,
                description=_(
                    "Skip if this file has already been transcribed and the record exists in the database"
                ),
            ),
        ],
    )

    def check_skip(
        self, task, context: PluginContext
    ) -> Optional[List]:
        from buzz.transcriber.transcriber import FileTranscriptionTask

        # URL downloads are saved under a fixed temp name ("audio.wav"), which
        # says nothing about the source and would match unrelated results, so
        # only the source URL stored in the database can identify them.
        if getattr(task, "source", None) == FileTranscriptionTask.Source.URL_IMPORT:
            url = getattr(task, "url", None)
            if not url or not context.config.get("check_database"):
                return None
            segments = self._find_db_segments_by_url(url, context)
            if segments is not None:
                context.log.info(
                    "Skipping transcription: found prior DB record for %s", url
                )
            return segments

        file_path = task.original_file_path or task.file_path
        if not file_path:
            return None

        if context.config.get("check_result_files"):
            stem = Path(file_path).stem
            segments = self._find_result_file_segments(file_path, stem, task, context)
            if segments is None and stem.endswith("_speech"):
                # Buzz 1.4.5 and older left "_speech" out of the exported name
                segments = self._find_result_file_segments(
                    file_path, stem[: -len("_speech")], task, context
                )
            if segments is not None:
                context.log.info(
                    "Skipping transcription: found existing result file for %s",
                    os.path.basename(file_path),
                )
                return segments

        if context.config.get("check_database"):
            segments = self._find_db_segments(file_path, context)
            if segments is not None:
                context.log.info(
                    "Skipping transcription: found prior DB record for %s",
                    os.path.basename(file_path),
                )
                return segments

        return None

    def _find_result_file_segments(
        self, file_path: str, stem: str, task, context: PluginContext
    ):
        from buzz.paths import safe_filename_component
        from buzz.transcriber.transcriber import OutputFormat

        # Match the name get_output_file_path writes, e.g. "what?" -> "what_"
        stem = safe_filename_component(stem)

        # A bare "{stem}*" would also match the results of "episode10.mp3"
        # when looking for "episode1.mp3", so only accept the file name itself
        # or the name the export template gives it
        patterns = [glob.escape(stem)]
        template_pattern = self._export_name_pattern(stem)
        if template_pattern is not None and template_pattern not in patterns:
            patterns.append(template_pattern)

        search_dirs = [Path(file_path).parent]
        if task.output_directory:
            search_dirs.append(Path(task.output_directory))

        # Text files have no timestamps, so use them only if there are no
        # subtitles in any of the folders
        for fmt in (OutputFormat.SRT, OutputFormat.VTT, OutputFormat.TXT):
            for search_dir in search_dirs:
                if not search_dir.is_dir():
                    continue
                for pattern in patterns:
                    for candidate in search_dir.glob(f"{pattern}.{fmt.value}"):
                        segments = self._parse_result_file(candidate, fmt, context)
                        if segments is not None:
                            return segments
        return None

    def _export_name_pattern(self, stem: str) -> Optional[str]:
        from buzz.settings.settings import Settings

        template = Settings().get_default_export_file_template()
        if "{{ input_file_name }}" not in template:
            return None
        return re.sub(
            r"\{\{ (\w+) \}\}",
            lambda m: glob.escape(stem) if m.group(1) == "input_file_name" else "*",
            glob.escape(template),
        )

    def _parse_result_file(self, path: Path, fmt, context: PluginContext):
        from buzz.transcriber.transcriber import OutputFormat, Segment

        try:
            with path.open("rb") as source:
                prefix = source.read(4)
                source.seek(0)
                # UTF-32 LE starts with the UTF-16 LE mark. Without a BOM,
                # keep requiring UTF-8 rather than guessing the encoding.
                if prefix.startswith((codecs.BOM_UTF32_LE, codecs.BOM_UTF32_BE)):
                    encoding = "utf-32"
                elif prefix.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
                    encoding = "utf-16"
                else:
                    encoding = "utf-8-sig"
                with io.TextIOWrapper(source, encoding=encoding) as reader:
                    text = reader.read()
            if fmt == OutputFormat.TXT:
                if not text.strip():
                    return None
                return [Segment(start=0, end=0, text=text.strip())]
            elif fmt == OutputFormat.SRT:
                return self._parse_srt(text) or None
            elif fmt == OutputFormat.VTT:
                return self._parse_vtt(text) or None
        except Exception as exc:
            context.log.warning("Failed to parse result file %s: %s", path, exc)
        return None

    def _split_cues(self, text: str) -> List[str]:
        """Split subtitle text into cue blocks.

        An empty line always ends a cue. A line with only whitespace can also be
        part of the cue text, so it ends a cue only if a new cue follows: a
        timestamp line, optionally after a cue number or identifier.
        """
        timestamp_line = re.compile(rf"\s*[\d:.,]+{_CUE_ARROW}")
        lines = text.strip().split("\n")
        blocks = [[]]
        blank_lines = []
        for i, line in enumerate(lines):
            if not line.strip():
                blank_lines.append(line)
                continue
            if blank_lines:
                if "" in blank_lines or any(
                    timestamp_line.match(header) for header in lines[i : i + 2]
                ):
                    blocks.append([])
                else:
                    blocks[-1].extend(blank_lines)
                blank_lines = []
            blocks[-1].append(line)
        return ["\n".join(block) for block in blocks]

    def _parse_srt(self, text: str) -> List:
        from buzz.transcriber.transcriber import Segment

        segments = []
        blocks = self._split_cues(text)
        for block in blocks:
            lines = block.strip().splitlines()
            if len(lines) < 3:
                continue
            m = re.match(
                rf"(\d+:\d+:\d+,\d+){_CUE_ARROW}(\d+:\d+:\d+,\d+)", lines[1]
            )
            if not m:
                continue
            start = self._ts_to_ms(m.group(1).replace(",", "."))
            end = self._ts_to_ms(m.group(2).replace(",", "."))
            body = "\n".join(lines[2:])
            segments.append(Segment(start=start, end=end, text=body))
        return segments

    def _parse_vtt(self, text: str) -> List:
        from buzz.transcriber.transcriber import Segment, webvtt_cue_arrows

        timestamp = r"(\d+:\d+:\d+\.\d+|[0-5]\d:[0-5]\d\.\d{3})"
        timing = re.compile(rf"{timestamp}{_CUE_ARROW}{timestamp}")
        segments = []
        blocks = self._split_cues(text)
        for block in blocks:
            lines = block.strip().splitlines()
            if len(lines) < 2 or re.match(r"NOTE(?:\s|$)", lines[0]):
                continue
            m = timing.match(lines[0])
            body_start = 1
            if not m and len(lines) >= 3:
                m = timing.match(lines[1])
                body_start = 2
            if not m:
                continue
            start = self._ts_to_ms(m.group(1))
            end = self._ts_to_ms(m.group(2))
            body = "\n".join(lines[body_start:])
            body = webvtt_cue_arrows(body, encode=False)
            segments.append(Segment(start=start, end=end, text=body))
        return segments

    def _ts_to_ms(self, ts: str) -> int:
        parts = ts.split(":")
        if len(parts) == 2:
            parts.insert(0, "0")
        h, m, s = int(parts[0]), int(parts[1]), float(parts[2])
        return round((h * 3600 + m * 60 + s) * 1000)

    def _find_db_segments(self, file_path: str, context: PluginContext):
        service = context.transcription_service
        filename = os.path.basename(file_path)
        return self._load_db_segments(
            lambda: service.find_completed_transcription_by_filename(filename),
            context,
        )

    def _find_db_segments_by_url(self, url: str, context: PluginContext):
        service = context.transcription_service
        return self._load_db_segments(
            lambda: service.find_completed_transcription_by_url(url), context
        )

    def _load_db_segments(self, find_id, context: PluginContext):
        try:
            tid = find_id()
            if tid is None:
                return None
            raw = context.transcription_service.get_transcription_segments(tid)
            return [s.to_segment() for s in raw]
        except Exception as exc:
            context.log.warning("DB check failed: %s", exc)
            return None
