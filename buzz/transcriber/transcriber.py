import copy
import datetime
import enum
import html
import logging
import os
import re
import uuid
from dataclasses import dataclass, field
from random import randint
from typing import Any, Dict, List, Optional, Tuple, Set

from dataclasses_json import dataclass_json, config, Exclude

from buzz import metadata_cache
from buzz.locale import _
from buzz.model_loader import TranscriptionModel
from buzz.paths import safe_filename_component
from buzz.settings.settings import Settings

DEFAULT_WHISPER_TEMPERATURE = (0.0, 0.2, 0.4, 0.6, 0.8, 1.0)


class Task(enum.Enum):
    TRANSLATE = "translate"
    TRANSCRIBE = "transcribe"


TASK_LABEL_TRANSLATIONS = {
    Task.TRANSLATE: _("Translate to English"),
    Task.TRANSCRIBE: _("Transcribe"),
}


@dataclass
class Segment:
    start: int  # start time in ms
    end: int  # end time in ms
    text: str
    translation: str = ""
    speaker: str = ""
    metadata: List[Dict[str, str]] = field(default_factory=list)


LANGUAGES = {
    "en": _("English"),
    "zh": _("Chinese"),
    "de": _("German"),
    "es": _("Spanish"),
    "ru": _("Russian"),
    "ko": _("Korean"),
    "fr": _("French"),
    "ja": _("Japanese"),
    "pt": _("Portuguese"),
    "tr": _("Turkish"),
    "pl": _("Polish"),
    "ca": _("Catalan"),
    "nl": _("Dutch"),
    "ar": _("Arabic"),
    "sv": _("Swedish"),
    "it": _("Italian"),
    "id": _("Indonesian"),
    "hi": _("Hindi"),
    "fi": _("Finnish"),
    "vi": _("Vietnamese"),
    "he": _("Hebrew"),
    "uk": _("Ukrainian"),
    "el": _("Greek"),
    "ms": _("Malay"),
    "cs": _("Czech"),
    "ro": _("Romanian"),
    "da": _("Danish"),
    "hu": _("Hungarian"),
    "ta": _("Tamil"),
    "no": _("Norwegian"),
    "th": _("Thai"),
    "ur": _("Urdu"),
    "hr": _("Croatian"),
    "bg": _("Bulgarian"),
    "lt": _("Lithuanian"),
    "la": _("Latin"),
    "mi": _("Maori"),
    "ml": _("Malayalam"),
    "cy": _("Welsh"),
    "sk": _("Slovak"),
    "te": _("Telugu"),
    "fa": _("Persian"),
    "lv": _("Latvian"),
    "bn": _("Bengali"),
    "sr": _("Serbian"),
    "az": _("Azerbaijani"),
    "sl": _("Slovenian"),
    "kn": _("Kannada"),
    "et": _("Estonian"),
    "mk": _("Macedonian"),
    "br": _("Breton"),
    "eu": _("Basque"),
    "is": _("Icelandic"),
    "hy": _("Armenian"),
    "ne": _("Nepali"),
    "mn": _("Mongolian"),
    "bs": _("Bosnian"),
    "kk": _("Kazakh"),
    "sq": _("Albanian"),
    "sw": _("Swahili"),
    "gl": _("Galician"),
    "mr": _("Marathi"),
    "pa": _("Punjabi"),
    "si": _("Sinhala"),
    "km": _("Khmer"),
    "sn": _("Shona"),
    "yo": _("Yoruba"),
    "so": _("Somali"),
    "af": _("Afrikaans"),
    "oc": _("Occitan"),
    "ka": _("Georgian"),
    "be": _("Belarusian"),
    "tg": _("Tajik"),
    "sd": _("Sindhi"),
    "gu": _("Gujarati"),
    "am": _("Amharic"),
    "yi": _("Yiddish"),
    "lo": _("Lao"),
    "uz": _("Uzbek"),
    "fo": _("Faroese"),
    "ht": _("Haitian Creole"),
    "ps": _("Pashto"),
    "tk": _("Turkmen"),
    "nn": _("Nynorsk"),
    "mt": _("Maltese"),
    "sa": _("Sanskrit"),
    "lb": _("Luxembourgish"),
    "my": _("Myanmar"),
    "bo": _("Tibetan"),
    "tl": _("Tagalog"),
    "mg": _("Malagasy"),
    "as": _("Assamese"),
    "tt": _("Tatar"),
    "haw": _("Hawaiian"),
    "ln": _("Lingala"),
    "ha": _("Hausa"),
    "ba": _("Bashkir"),
    "jw": _("Javanese"),
    "su": _("Sundanese"),
    "yue": _("Cantonese"),
}

# Languages written without spaces between words. Word-level timings give one
# segment per character for these.
NON_SPACE_LANGUAGES = {"zh", "yue", "ja", "th", "lo", "km", "my"}

# Matches a word-level segment that ends a sentence, for the transcript resizers
SENTENCE_END = re.compile(r".*[.!?。！？।۔؟]")


def segment_separator(
    language: Optional[str],
    task: "Task | str | None",
    word_level_timings: "bool | int | None",
    transcription_id: "uuid.UUID | str | None" = None,
) -> str:
    """Return what to put between segments when joining them into running text.

    Nothing for word-level segments of a language written without spaces. Whole
    sentences keep the space, as do translations, which are in English.
    ``strip_segment_text`` keeps the spaces such a language does have.

    Without a language, the one the engine detected for ``transcription_id`` is
    used.
    """
    if not word_level_timings or task in (Task.TRANSLATE, Task.TRANSLATE.value):
        return " "
    if not language and transcription_id is not None:
        language = metadata_cache.detected_language(transcription_id)
    return "" if language in NON_SPACE_LANGUAGES else " "


DEFAULT_PARAGRAPH_SPLIT_TIME = 2000


def get_paragraph_split_time() -> int:
    """Return the silence, in milliseconds, that starts a new paragraph."""
    value = os.getenv("BUZZ_PARAGRAPH_SPLIT_TIME")
    if value is None:
        return DEFAULT_PARAGRAPH_SPLIT_TIME
    try:
        return int(value)
    except ValueError:
        logging.warning(
            "Invalid BUZZ_PARAGRAPH_SPLIT_TIME %r, using %s",
            value,
            DEFAULT_PARAGRAPH_SPLIT_TIME,
        )
        return DEFAULT_PARAGRAPH_SPLIT_TIME


# Only the timing arrow and its escaped spellings are special here. Leave
# unrelated WebVTT markup and character references alone.
_WEBVTT_ARROW = re.compile(r"--(>|&(?:amp;)*gt;)")


def webvtt_cue_arrows(text: str, *, encode: bool) -> str:
    """Escape timing arrows for export, or undo one layer on import."""
    transform = html.escape if encode else html.unescape
    return _WEBVTT_ARROW.sub(lambda match: "--" + transform(match[1]), text)


def strip_segment_text(text: str, separator: str) -> str:
    """Strip a segment's text before joining it with ``segment_separator``.

    Without a separator, a space after the text is the engine's own, for example
    between English words in Chinese speech, and stays.
    """
    stripped = text.strip()
    if stripped and not separator and text[-1].isspace():
        return stripped + " "
    return stripped


def strip_segments(segments: List[Segment], separator: str) -> None:
    """Strip the text of new segments.

    Engines put a word's space before it. Without a separator, it is kept after
    the previous word, where it doesn't indent the text.
    """
    previous = None
    for segment in segments:
        # Plugin engines and OpenAI-compatible servers can return None
        text = segment.text or ""
        if previous and not separator and text[:1].isspace():
            previous.text = previous.text.rstrip() + " "
        segment.text = strip_segment_text(text, separator)
        if segment.text:
            previous = segment


def join_words(texts: List[str], separator: str) -> List[str]:
    """Add the spaces between words, for stable-ts to regroup them.

    Without a separator, the words' own spaces are moved from after a word to
    before the next one. stable-ts looks for punctuation at the end of a word,
    so a space there would split "。" from its sentence.
    """
    if separator:
        return [text + separator for text in texts]
    words = []
    space = ""
    for text in texts:
        words.append(space + text.rstrip())
        space = " " if text[-1:].isspace() else ""
    return words


@dataclass()
class TranscriptionOptions:
    language: Optional[str] = None
    task: Task = Task.TRANSCRIBE
    model: TranscriptionModel = field(default_factory=TranscriptionModel)
    word_level_timings: bool = False
    extract_speech: bool = False
    temperature: Tuple[float, ...] = DEFAULT_WHISPER_TEMPERATURE
    initial_prompt: str = ""
    openai_access_token: str = field(
        default="", metadata=config(exclude=Exclude.ALWAYS)
    )
    enable_llm_translation: bool = False
    llm_prompt: str = ""
    llm_model: str = ""
    silence_threshold: float = 0.0025
    line_separator: str = "\n\n"
    transcription_step: float = 3.5
    # ModelType.PLUGIN: values of the engine's options, keyed by option key.
    plugin_options: Dict[str, Any] = field(default_factory=dict)


@dataclass()
class FileTranscriptionOptions:
    file_paths: Optional[List[str]] = None
    url: Optional[str] = None
    output_formats: Set["OutputFormat"] = field(default_factory=set)


@dataclass_json
@dataclass
class FileTranscriptionTask:
    class Status(enum.Enum):
        QUEUED = "queued"
        IN_PROGRESS = "in_progress"
        COMPLETED = "completed"
        FAILED = "failed"
        CANCELED = "canceled"
        SKIPPED = "skipped"

    class Source(enum.Enum):
        FILE_IMPORT = "file_import"
        URL_IMPORT = "url_import"
        FOLDER_WATCH = "folder_watch"

    transcription_options: TranscriptionOptions
    file_transcription_options: FileTranscriptionOptions
    model_path: str
    # deprecated: use uid
    id: int = field(default_factory=lambda: randint(0, 100_000_000))
    uid: uuid.UUID = field(default_factory=uuid.uuid4)
    segments: List[Segment] = field(default_factory=list)
    status: Optional[Status] = None
    fraction_completed = 0.0
    error: Optional[str] = None
    queued_at: Optional[datetime.datetime] = None
    started_at: Optional[datetime.datetime] = None
    completed_at: Optional[datetime.datetime] = None
    output_directory: Optional[str] = None
    source: Source = Source.FILE_IMPORT
    file_path: Optional[str] = None
    original_file_path: Optional[str] = None  # Original path before speech extraction
    delete_source_file: bool = False
    identify_speakers: bool = False
    speaker_diarizer: str = "msdd"
    speaker_count: Optional[int] = None
    merge_speaker_sentences: bool = True
    url: Optional[str] = None
    display_name: Optional[str] = None
    media_id: Optional[str] = None  # The site's id of URL media, e.g. a YouTube video id
    fraction_downloaded: float = 0.0

    def __post_init__(self):
        # Ensure shared UI settings do not affect queued task
        self.transcription_options = copy.deepcopy(self.transcription_options)


class OutputFormat(enum.Enum):
    TXT = "txt"
    SRT = "srt"
    VTT = "vtt"


SUPPORTED_AUDIO_EXTENSIONS = (
    ".mp3", ".wav", ".m4a", ".m4b", ".aac", ".ogg", ".opus", ".flac",
)
SUPPORTED_VIDEO_EXTENSIONS = (
    ".mp4", ".m4v", ".webm", ".ogm", ".mov", ".mkv", ".avi", ".wmv",
)
SUPPORTED_EXTENSIONS = frozenset(
    SUPPORTED_AUDIO_EXTENSIONS + SUPPORTED_VIDEO_EXTENSIONS
)


def _file_dialog_patterns(extensions) -> str:
    return " ".join(f"*{extension}" for extension in extensions)


SUPPORTED_AUDIO_FORMATS = ";;".join(
    [
        f"Media files ({_file_dialog_patterns(SUPPORTED_AUDIO_EXTENSIONS + SUPPORTED_VIDEO_EXTENSIONS)})",
        f"Audio files ({_file_dialog_patterns(SUPPORTED_AUDIO_EXTENSIONS)})",
        f"Video files ({_file_dialog_patterns(SUPPORTED_VIDEO_EXTENSIONS)})",
        "All files (*.*)",
    ]
)


def _model_size_label(model: TranscriptionModel) -> str:
    """The ``{{ model_size }}`` of export file names."""
    from buzz.model_loader import ModelType

    if model.model_type == ModelType.PLUGIN:
        return safe_filename_component(model.plugin_model_id or "", fallback="")
    if model.whisper_model_size is not None:
        return model.whisper_model_size.value
    return ""


# Ends the name of the temporary file "Extract speech" writes next to the source,
# e.g. "talk_buzz_speech.mp3". Distinctive, so it doesn't match a user's own file.
DEFAULT_EXTRACTED_SPEECH_SUFFIX = "_buzz_speech"


def get_extracted_speech_ending() -> str:
    """Return the suffix and extension of extracted speech files."""
    suffix = os.getenv("BUZZ_EXTRACTED_SPEECH_SUFFIX", DEFAULT_EXTRACTED_SPEECH_SUFFIX)
    # Without a suffix the extracted speech of "talk.mp3" would replace "talk.mp3"
    if not suffix.strip() or safe_filename_component(suffix) != suffix:
        logging.warning(
            "Invalid BUZZ_EXTRACTED_SPEECH_SUFFIX %r, using %s",
            suffix,
            DEFAULT_EXTRACTED_SPEECH_SUFFIX,
        )
        suffix = DEFAULT_EXTRACTED_SPEECH_SUFFIX
    return f"{suffix}.mp3"


def get_output_file_path(
    file_path: str,
    task: Task,
    language: Optional[str],
    model: TranscriptionModel,
    output_format: OutputFormat,
    output_directory: str | None = None,
    export_file_name_template: str | None = None,
    display_name: str | None = None,
):
    input_file_name = display_name or os.path.splitext(os.path.basename(file_path))[0]
    input_file_name = safe_filename_component(input_file_name)
    date_time_now = datetime.datetime.now().strftime("%d-%b-%Y %H-%M-%S")

    export_file_name_template = (
        export_file_name_template
        if export_file_name_template is not None
        else Settings().get_default_export_file_template()
    )

    output_file_name = (
        export_file_name_template.replace("{{ input_file_name }}", input_file_name)
        .replace("{{ task }}", task.value)
        .replace("{{ language }}", language or "")
        .replace("{{ model_type }}", model.model_type.value)
        .replace("{{ model_size }}", _model_size_label(model))
        .replace("{{ date_time }}", date_time_now)
        + f".{output_format.value}"
    )

    output_directory = output_directory or os.path.dirname(file_path)
    return os.path.join(output_directory, output_file_name)
