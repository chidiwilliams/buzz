import os
import re
import logging
import queue

from typing import Dict, Optional, List, Tuple
from PyQt6.QtCore import QObject, pyqtSignal

from buzz.settings.settings import Settings
from buzz.store.keyring_store import get_password, Key
from buzz.transcriber.transcriber import TranscriptionOptions
from buzz.widgets.transcriber.advanced_settings_dialog import AdvancedSettingsDialog


BATCH_SIZE = 10
# Local LLMs can be slow, give them plenty of time to respond
TRANSLATION_TIMEOUT_SECONDS = 600.0


class Translator(QObject):
    translation = pyqtSignal(str, int)
    finished = pyqtSignal()

    def __init__(
        self,
        transcription_options: TranscriptionOptions,
        advanced_settings_dialog: AdvancedSettingsDialog,
        parent: Optional[QObject] = None,
    ) -> None:
        super().__init__(parent)

        logging.debug(f"Translator init: {transcription_options}")

        self.transcription_options = transcription_options
        self.advanced_settings_dialog = advanced_settings_dialog
        self.advanced_settings_dialog.transcription_options_changed.connect(
            self.on_transcription_options_changed
        )

        self.queue = queue.Queue()

        settings = Settings()
        custom_openai_base_url = os.getenv(
            "BUZZ_TRANSLATION_API_BASE_URL",
            # Name the docs gave before #1058, still read for existing setups
            os.getenv(
                "BUZZ_TRANSLATION_API_BASE_URl",
                settings.value(
                    key=Settings.Key.CUSTOM_OPENAI_BASE_URL, default_value=""
                )
            )
        )
        self.openai_api_key = os.getenv(
            "BUZZ_TRANSLATION_API_KEY",
            get_password(Key.OPENAI_API_KEY)
        )
        self.openai_base_url = custom_openai_base_url if custom_openai_base_url else None
        self._openai_client = None

    @property
    def openai_client(self):
        # Created on the first translation, as importing openai takes about
        # half a second and every transcription viewer creates a Translator
        if self._openai_client is None:
            from openai import OpenAI

            self._openai_client = OpenAI(
                api_key=self.openai_api_key,
                base_url=self.openai_base_url,
                max_retries=0
            )
        return self._openai_client

    def _translate_single(self, transcript: str, transcript_id: int) -> Tuple[str, int]:
        """Translate a single transcript via the API. Returns (translation, transcript_id)."""
        try:
            completion = self.openai_client.chat.completions.create(
                model=self.transcription_options.llm_model,
                messages=[
                    {"role": "system", "content": self.transcription_options.llm_prompt},
                    {"role": "user", "content": transcript}
                ],
                timeout=TRANSLATION_TIMEOUT_SECONDS,
            )
        except Exception as e:
            completion = None
            logging.error(f"Translation error! Server response: {e}")

        if completion and completion.choices and completion.choices[0].message:
            logging.debug(f"Received translation response: {completion}")
            # The content is None when the model refuses or the reply is filtered
            return completion.choices[0].message.content or "", transcript_id
        else:
            logging.error(f"Translation error! Server response: {completion}")
            # Translation error
            return "", transcript_id

    def _translate_batch(self, items: List[Tuple[str, int]]) -> List[Tuple[str, int]]:
        """Translate multiple transcripts in a single API call.
        Returns list of (translation, transcript_id) in the same order as input."""
        numbered_parts = []
        for i, (transcript, _) in enumerate(items, 1):
            numbered_parts.append(f"[{i}] {transcript}")
        combined = "\n".join(numbered_parts)

        batch_prompt = (
            f"{self.transcription_options.llm_prompt}\n\n"
            f"You will receive {len(items)} numbered texts. "
            f"Process each one separately according to the instruction above "
            f"and return them in the exact same numbered format, e.g.:\n"
            f"[1] processed text\n[2] processed text"
        )

        try:
            completion = self.openai_client.chat.completions.create(
                model=self.transcription_options.llm_model,
                messages=[
                    {"role": "system", "content": batch_prompt},
                    {"role": "user", "content": combined}
                ],
                timeout=TRANSLATION_TIMEOUT_SECONDS,
            )
        except Exception as e:
            completion = None
            logging.error(f"Batch translation error! Server response: {e}")

        # The content is None when the model refuses or the reply is filtered
        if not (completion and completion.choices and completion.choices[0].message and completion.choices[0].message.content):
            logging.error(f"Batch translation error! Server response: {completion}")
            # Translation error
            return [("", tid) for _, tid in items]

        response_text = completion.choices[0].message.content
        logging.debug(f"Received batch translation response: {response_text}")

        translations = self._parse_batch_response(response_text, len(items))

        results = []
        for i, (_, transcript_id) in enumerate(items):
            if i < len(translations):
                results.append((translations[i], transcript_id))
            else:
                # Translation error
                results.append(("", transcript_id))
        return results

    @staticmethod
    def _split_numbered(response: str, marker: str) -> Dict[int, str]:
        """Split a response on [N] markers into {N: text}."""
        # re.split with a group returns: [before, group1, after1, group2, after2, ...]
        parts = re.split(marker, response, flags=re.MULTILINE)
        return {
            int(parts[i]): parts[i + 1].strip()
            for i in range(1, len(parts) - 1, 2)
        }

    @staticmethod
    def _parse_batch_response(response: str, expected_count: int) -> List[str]:
        """Parse a numbered batch response like '[1] text\\n[2] text' into a list of strings."""
        expected = range(1, expected_count + 1)

        # Split only on markers that start a line, so a reference like "[2]"
        # inside a translation stays part of its text
        translations = Translator._split_numbered(response, r'^[ \t]*\[(\d+)\]')

        if not all(i in translations for i in expected):
            # The reply did not put each entry on its own line (several on one
            # line, bullets, numbering), so split on every marker instead
            translations = Translator._split_numbered(response, r'\[(\d+)\]')

        return [translations.get(i, "") for i in expected]

    def start(self):
        logging.debug("Starting translation queue")

        while True:
            item = self.queue.get()  # Block until item available

            # Check for sentinel value (None means stop)
            if item is None:
                logging.debug("Translation queue received stop signal")
                break

            # Collect a batch: start with the first item, then drain more
            batch = [item]
            stop_after_batch = False
            while len(batch) < BATCH_SIZE:
                try:
                    next_item = self.queue.get_nowait()
                    if next_item is None:
                        stop_after_batch = True
                        break
                    batch.append(next_item)
                except queue.Empty:
                    break

            if len(batch) == 1:
                transcript, transcript_id = batch[0]
                translation, tid = self._translate_single(transcript, transcript_id)
                self.translation.emit(translation, tid)
            else:
                logging.debug(f"Translating batch of {len(batch)} in single request")
                results = self._translate_batch(batch)
                for translation, tid in results:
                    self.translation.emit(translation, tid)

            if stop_after_batch:
                logging.debug("Translation queue received stop signal")
                break

        logging.debug("Translation queue stopped")
        self.finished.emit()

    def on_transcription_options_changed(
        self, transcription_options: TranscriptionOptions
    ):
        self.transcription_options = transcription_options

    def enqueue(self, transcript: str, transcript_id: Optional[int] = None):
        self.queue.put((transcript, transcript_id))

    def stop(self):
        # Send sentinel value to unblock and stop the worker thread
        self.queue.put(None)
