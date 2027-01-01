import logging
import math
import os
import sys
import subprocess
import tempfile
import threading

from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from pathlib import Path
from typing import Any, List, Optional, Tuple

from PyQt6.QtCore import QObject
from openai import OpenAI

from buzz import metadata_cache, whisper_audio
from buzz.settings.settings import Settings
from buzz.transcriber import openai_transcription
from buzz.transcriber.file_transcriber import FileTranscriber, app_env
from buzz.transcriber.transcriber import FileTranscriptionTask, Segment, Task

PARALLEL_REQUESTS = 4


def append_segment(result, txt: bytes, start: int, end: int):
    """Append a segment, with start and end in ms."""
    if txt == b'':
        return True

    # try-catch will guard against multi-byte utf-8 characters
    # https://github.com/ggerganov/whisper.cpp/issues/1798
    try:
        result.append(
            Segment(
                start=start,
                end=end,
                text=txt.decode("utf-8"),
            )
        )

        return True
    except UnicodeDecodeError:
        return False

class OpenAIWhisperAPIFileTranscriber(FileTranscriber):
    def __init__(self, task: FileTranscriptionTask, parent: Optional["QObject"] = None):
        super().__init__(task=task, parent=parent)
        settings = Settings()
        custom_openai_base_url = settings.value(
            key=Settings.Key.CUSTOM_OPENAI_BASE_URL, default_value=""
        )
        self.task = task.transcription_options.task
        self.openai_client = OpenAI(
            api_key=self.transcription_task.transcription_options.openai_access_token,
            base_url=custom_openai_base_url if custom_openai_base_url else None,
            max_retries=0
        )
        # The client's URL, as it can also come from OPENAI_BASE_URL
        base_url = self.openai_client.base_url
        self.is_openai = openai_transcription.is_openai_url(base_url)
        self.whisper_api_model = openai_transcription.resolve_model(
            settings.value(key=Settings.Key.OPENAI_API_MODEL, default_value=""),
            base_url,
        )
        self._stopped = threading.Event()
        self.word_level_timings = self.transcription_task.transcription_options.word_level_timings
        self.api_responses = []
        self._temporary_files: List[str] = []
        logging.debug("Will use whisper API on %s, %s",
                      base_url, self.whisper_api_model)

    def transcribe(self) -> List[Segment]:
        # Full responses of each request, with data that is not saved as
        # segments, e.g. avg_logprob and no_speech_prob
        self.api_responses = []
        segments = self._transcribe()
        metadata_cache.save_metadata(
            self.transcription_task.uid,
            metadata_cache.OPENAI_API,
            {"model": self.whisper_api_model, "responses": self.api_responses},
        )
        return segments

    def _transcribe(self) -> List[Segment]:
        logging.debug(
            "Starting OpenAI API file transcription, file path = %s, task = %s",
            self.transcription_task.file_path,
            self.task,
        )

        # The translations endpoint of OpenAI goes away with whisper-1, other
        # servers keep theirs
        if openai_transcription.is_text_only_model(self.whisper_api_model) and (
            self.is_openai or self.task == Task.TRANSCRIBE
        ):
            return self._transcribe_spans()

        mp3_file = self._temporary_mp3_path()

        try:
            return self._convert_and_transcribe(mp3_file)
        finally:
            self._remove_temporary_file(mp3_file)

    def _transcribe_spans(self) -> List[Segment]:
        """Transcribe with a model that returns no timestamps.

        The audio is cut at pauses and each part becomes a segment, so its times
        are known without the API. These are phrases also when word-level
        timings are on, as there is nothing to tell the times of words from.
        """
        samples = whisper_audio.load_audio(self.transcription_task.file_path)
        sample_rate = whisper_audio.SAMPLE_RATE
        spans = openai_transcription.split_at_pauses(samples, sample_rate)
        self.progress.emit((0, 100))

        # One failed request would lose the whole file, so these are retried
        client = self.openai_client.with_options(max_retries=4, timeout=120)
        results: List[Optional[Tuple[Any, str]]] = [None] * len(spans)
        executor = ThreadPoolExecutor(max_workers=PARALLEL_REQUESTS)
        try:
            pending = {
                executor.submit(
                    self._transcribe_span, client, samples[start:end], sample_rate
                ): index
                for index, (start, end, _, _) in enumerate(spans)
            }
            while pending:
                if self._stopped.is_set():
                    raise Exception("Transcription canceled")
                done, _ = wait(pending, timeout=0.5, return_when=FIRST_COMPLETED)
                for future in done:
                    results[pending.pop(future)] = future.result()
                if done:
                    self.progress.emit((len(spans) - len(pending), len(spans)))
        finally:
            # Requests not sent yet are dropped, also after an error
            executor.shutdown(wait=False, cancel_futures=True)

        segments = []
        for (start, _, speech_start, speech_end), (response, text) in zip(spans, results):
            self.api_responses.append(
                {"offset_ms": round(start * 1000 / sample_rate), "response": response}
            )
            if text.strip():
                segments.append(
                    Segment(
                        round(speech_start * 1000 / sample_rate),
                        round(speech_end * 1000 / sample_rate),
                        text,
                    )
                )
        return segments

    def _transcribe_span(self, client, samples, sample_rate) -> Tuple[Any, str]:
        options = self.transcription_task.transcription_options
        response = openai_transcription.create_transcription(
            client,
            model=self.whisper_api_model,
            file=openai_transcription.encode_audio(samples, sample_rate),
            response_format="json",
            language=options.language,
            prompt=options.initial_prompt,
        )
        text = response.text
        if self.task == Task.TRANSLATE and not self._stopped.is_set():
            text = openai_transcription.translate_to_english(client, text)
        return response, text

    def stop(self):
        super().stop()
        self._stopped.set()

    def _temporary_mp3_path(self) -> str:
        path = str(Path(tempfile.mktemp() + ".mp3").resolve())
        self._temporary_files.append(path)
        return path

    @staticmethod
    def _remove_temporary_file(path: str) -> None:
        try:
            os.remove(path)
        except OSError:
            pass

    def remove_temporary_files(self):
        for path in self._temporary_files:
            self._remove_temporary_file(path)

    def _convert_and_transcribe(self, mp3_file: str) -> List[Segment]:
        cmd = [
            "ffmpeg",
            "-threads", "0",
            "-loglevel", "panic",
            "-i", self.transcription_task.file_path, mp3_file
        ]

        if sys.platform == "win32":
            si = subprocess.STARTUPINFO()
            si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
            si.wShowWindow = subprocess.SW_HIDE
            result = subprocess.run(
                cmd,
                capture_output=True,
                startupinfo=si,
                env=app_env,
                creationflags = subprocess.CREATE_NO_WINDOW
            )
        else:
            result = subprocess.run(cmd, capture_output=True)

        if result.returncode != 0:
            logging.warning(f"FFMPEG audio load warning. Process return code was not zero: {result.returncode}")

        if len(result.stderr):
            logging.warning(f"FFMPEG audio load error. Error: {result.stderr.decode()}")
            raise Exception(f"FFMPEG Failed to load audio: {result.stderr.decode()}")

        # fmt: off
        cmd = [
            "ffprobe",
            "-v", "error",
            "-show_entries", "format=duration",
            "-of", "default=noprint_wrappers=1:nokey=1",
            mp3_file,
        ]

        # fmt: on
        if sys.platform == "win32":
            si = subprocess.STARTUPINFO()
            si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
            si.wShowWindow = subprocess.SW_HIDE

            duration_secs = float(
                subprocess.run(
                    cmd,
                    capture_output=True,
                    check=True,
                    startupinfo=si,
                    env=app_env,
                    creationflags=subprocess.CREATE_NO_WINDOW
                ).stdout.decode("utf-8"),
            )
        else:
            duration_secs = float(
                subprocess.run(cmd, capture_output=True, check=True).stdout.decode("utf-8")
            )

        total_size = os.path.getsize(mp3_file)
        max_chunk_size = 25 * 1024 * 1024

        self.progress.emit((0, 100))

        if total_size < max_chunk_size:
            return self.get_segments_for_file(mp3_file)

        # If the file is larger than 25MB, split into chunks
        # and transcribe each chunk separately
        num_chunks = math.ceil(total_size / max_chunk_size)
        chunk_duration = duration_secs / num_chunks

        segments = []

        for i in range(num_chunks):
            chunk_start = i * chunk_duration
            chunk_end = min((i + 1) * chunk_duration, duration_secs)

            chunk_file = self._temporary_mp3_path()

            try:
                # fmt: off
                cmd = [
                    "ffmpeg",
                    "-i", mp3_file,
                    "-ss", str(chunk_start),
                    "-to", str(chunk_end),
                    "-c", "copy",
                    chunk_file,
                ]
                # fmt: on
                if sys.platform == "win32":
                    si = subprocess.STARTUPINFO()
                    si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
                    si.wShowWindow = subprocess.SW_HIDE
                    subprocess.run(
                        cmd,
                        capture_output=True,
                        check=True,
                        startupinfo=si,
                        env=app_env,
                        creationflags=subprocess.CREATE_NO_WINDOW
                    )
                else:
                    subprocess.run(cmd, capture_output=True, check=True)

                logging.debug('Created chunk file "%s"', chunk_file)

                segments.extend(
                    self.get_segments_for_file(
                        chunk_file, offset_ms=int(chunk_start * 1000)
                    )
                )
            finally:
                self._remove_temporary_file(chunk_file)
            self.progress.emit((i + 1, num_chunks))

        return segments

    @staticmethod
    def get_value(segment, key, default=None):
        if hasattr(segment, key):
            return getattr(segment, key)
        if isinstance(segment, dict):
            return segment.get(key, default)
        return default

    def get_segments_for_file(self, file: str, offset_ms: int = 0):
        with open(file, "rb") as file:
            text_only = openai_transcription.is_text_only_model(self.whisper_api_model)
            response_format = "json" if text_only else "verbose_json"

            options = {
                "model": self.whisper_api_model,
                "file": file,
                "response_format": response_format,
                "prompt": self.transcription_task.transcription_options.initial_prompt,
            }

            if self.transcription_task.transcription_options.task == Task.TRANSCRIBE:
                # The translations endpoint has no such option and gives
                # segment timings only
                if self.word_level_timings:
                    options["timestamp_granularities"] = ["word"]

                transcript = self.openai_client.audio.transcriptions.create(
                    **options,
                    language=self.transcription_task.transcription_options.language,
                )
            else:
                transcript = self.openai_client.audio.translations.create(**options)
            self.api_responses.append({"offset_ms": offset_ms, "response": transcript})

            segments = getattr(transcript, "segments", None)

            words = getattr(transcript, "words", None)
            if words is None and "words" in transcript.model_extra:
                words = transcript.model_extra["words"]

            if segments is None:
                if "segments" in transcript.model_extra:
                    segments = transcript.model_extra["segments"]
                else:
                    # Some models return only text without segments/timestamps
                    segments = [{"text": transcript.text, "start": 0, "end": 0, "words": words}]

            result_segments = []
            if self.word_level_timings:

                # Speaches returns a single word list alongside segment timestamps.
                if words and not any(self.get_value(s, "words") for s in segments):
                    segments = [{"words": words}]

                # Detect response from whisper.cpp API. OpenAI segments have
                # the same tokens, avg_logprob and no_speech_prob, but only
                # whisper.cpp puts the words inside each segment. It leaves them
                # out of segments that have only special tokens.
                worded_segment = next((s for s in segments if self.get_value(s, "words")), None)
                is_whisper_cpp = (worded_segment and hasattr(worded_segment, "tokens")
                                  and hasattr(worded_segment, "avg_logprob") and hasattr(worded_segment, "no_speech_prob"))

                if is_whisper_cpp:
                    txt_buffer = b''
                    txt_start = 0
                    txt_end = 0

                    for segment in segments:
                        segment_words = self.get_value(segment, "words")
                        if not segment_words:
                            # Keep the text, if there is any
                            text = self.get_value(segment, "text", "")
                            if text.strip():
                                result_segments.append(
                                    Segment(
                                        round(self.get_value(segment, "start", 0) * 1000 + offset_ms),
                                        round(self.get_value(segment, "end", 0) * 1000 + offset_ms),
                                        text,
                                    )
                                )
                            continue

                        for word in segment_words:

                            txt = self.get_value(word, "word").encode("utf-8")
                            # whisper.cpp server gives word times in seconds
                            start = round(self.get_value(word, "start") * 1000 + offset_ms)
                            end = round(self.get_value(word, "end") * 1000 + offset_ms)

                            if txt.startswith(b' ') and append_segment(result_segments, txt_buffer, txt_start, txt_end):
                                txt_buffer = txt
                                txt_start = start
                                txt_end = end
                                continue

                            if txt.startswith(b', ') and txt_buffer:
                                txt_buffer += b','
                                append_segment(result_segments, txt_buffer, txt_start, txt_end)
                                txt_buffer = txt.lstrip(b',')
                                txt_start = start
                                txt_end = end
                                continue

                            if not txt_buffer:
                                txt_start = start
                            txt_buffer += txt
                            txt_end = end

                        # Append the last segment
                        append_segment(result_segments, txt_buffer, txt_start, txt_end)
                        txt_buffer = b''

                else:
                    for segment in segments:
                        words = self.get_value(segment, "words")
                        if words is None:
                            # No word timings in the response (some
                            # models), so keep the segment text
                            result_segments.append(
                                Segment(
                                    round(self.get_value(segment, "start", 0) * 1000 + offset_ms),
                                    round(self.get_value(segment, "end", 0) * 1000 + offset_ms),
                                    self.get_value(segment, "text", ""),
                                )
                            )
                            continue

                        for word in words:
                            result_segments.append(
                                Segment(
                                    round(self.get_value(word, "start") * 1000 + offset_ms),
                                    round(self.get_value(word, "end") * 1000 + offset_ms),
                                    self.get_value(word, "word"),
                                )
                            )
            else:
                result_segments = [
                    Segment(
                        round(self.get_value(segment, "start", 0) * 1000 + offset_ms),
                        round(self.get_value(segment, "end", 0) * 1000 + offset_ms),
                        self.get_value(segment, "text", ""),
                    )
                    for segment in segments
                ]

            return result_segments
