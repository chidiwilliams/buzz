"""
Plugin contract for Buzz.

A plugin is a folder containing a ``plugin.py`` module that defines exactly one
subclass of :class:`BuzzPlugin`. The subclass declares its identity, configuration
schema and (optionally) pip dependencies via a ``metadata`` class attribute, and
overrides the lifecycle hooks it cares about.

Thread-safety contract (enforced by the host, important for plugin authors):

- ``before_transcription`` runs on the transcription **worker thread**. It may
  read/modify the source audio file and return a new file path. It must NOT
  touch the database, Qt widgets or anything main-thread bound.
- ``after_transcription`` and ``on_complete`` run on a **background thread** but
  are given access to :class:`PluginContext` whose ``transcription_service`` is
  used by the host on the main thread. Plugins may call it; the host marshals
  the segment save back to the main thread. Plugins must never touch Qt widgets.
- ``on_viewer_closed`` runs on a **background thread** (on the main thread while
  Buzz quits), with the same ``transcription_service`` access. Plugins must never
  touch Qt widgets.

A plugin may also provide **transcription engines** (since Buzz 1.4.6) by
returning :class:`TranscriptionEngine` instances from
:meth:`BuzzPlugin.transcription_engines`. The engines of enabled plugins are
offered next to Buzz's own engines in the file import, folder watch and live
recording dialogs.
"""

import enum
import importlib.util
import json
import logging
import os
import sys
import uuid
from dataclasses import dataclass, field
from types import ModuleType
from typing import (
    Any,
    Callable,
    Dict,
    List,
    Optional,
    Sequence,
    Tuple,
    Union,
    TYPE_CHECKING,
)

from buzz.paths import safe_filename_component

if TYPE_CHECKING:
    import numpy as np

    from buzz.db.entity.transcription import Transcription
    from buzz.transcriber.transcriber import FileTranscriptionTask, Segment

logger = logging.getLogger(__name__)


def _current_locale() -> str:
    """Return the active UI locale name, e.g. ``lv_LV`` or ``en_US``."""
    try:
        from PyQt6.QtCore import QLocale
        from buzz.settings.settings import Settings

        return Settings().value(Settings.Key.UI_LOCALE, QLocale().name())
    except Exception:  # pragma: no cover - defensive, e.g. no QApplication
        return "en_US"


def plugin_gettext(plugin_file: str) -> Callable[[str], str]:
    """Return a translator function for a plugin, à la Buzz's ``_``.

    Looks for translation files next to the plugin in a ``locale`` folder:
    ``locale/<locale>.json`` (e.g. ``lv_LV.json``) with a fallback to the
    language-only file (``lv.json``). Each file maps the source English string
    to its translation::

        { "AI Summary": "MI kopsavilkums" }

    Usage inside a plugin's ``plugin.py``::

        from buzz.plugins.base import plugin_gettext
        _ = plugin_gettext(__file__)
        ...
        name=_("AI Summary")

    Strings without a translation (or when no locale file exists) fall through
    unchanged, so plugins remain fully usable without any locale files.
    """
    locale_dir = os.path.join(os.path.dirname(os.path.abspath(plugin_file)), "locale")
    locale = _current_locale()
    candidates = [locale]
    if "_" in locale:
        candidates.append(locale.split("_", 1)[0])

    translations: dict = {}
    for name in candidates:
        path = os.path.join(locale_dir, f"{name}.json")
        if os.path.isfile(path):
            try:
                with open(path, encoding="utf-8") as f:
                    translations = json.load(f)
                break
            except (json.JSONDecodeError, IOError) as exc:
                logger.warning("Failed to load plugin locale %s: %s", path, exc)

    def translate(text: str) -> str:
        value = translations.get(text)
        return value if value else text

    return translate


def import_plugin_module(plugin_file: str, name: str) -> ModuleType:
    """Import a helper module that sits next to a plugin's ``plugin.py``.

    Buzz loads ``plugin.py`` on its own, not as part of a package, so a plugin
    cannot ``import`` its sibling files directly. Use this instead::

        runtime = import_plugin_module(__file__, "runtime")  # loads runtime.py

    The module is imported once and cached in ``sys.modules`` under a name
    scoped to the plugin folder. Call it where the module is needed, not at
    the top of ``plugin.py``, to keep heavy imports out of Buzz's startup.
    """
    plugin_dir = os.path.dirname(os.path.abspath(plugin_file))
    module_name = f"buzz_plugin_{os.path.basename(plugin_dir)}_{name}"
    module = sys.modules.get(module_name)
    if module is not None:
        return module
    path = os.path.join(plugin_dir, f"{name}.py")
    spec = importlib.util.spec_from_file_location(module_name, path)
    if spec is None or spec.loader is None:
        raise ImportError(f"Cannot import plugin module {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    try:
        spec.loader.exec_module(module)
    except BaseException:
        sys.modules.pop(module_name, None)
        raise
    return module


def export_title_and_stem(task: "FileTranscriptionTask") -> Tuple[str, str]:
    """Return the title of a task's media and the file name, without extension,
    for a file a plugin writes about it."""
    title = getattr(task, "display_name", None)
    if title:
        # URL downloads are all saved as "audio.wav", only the title tells them
        # apart. Broken characters (lone surrogates) can't be in a file name.
        stem = safe_filename_component(title).encode("utf-8", "ignore")
        return title, stem.decode("utf-8") or "transcript"

    # With "Extract speech", file_path is the temporary "_buzz_speech.mp3" and
    # original_file_path the real source.
    source_path = (
        getattr(task, "original_file_path", None) or task.file_path or "transcript"
    )
    stem = os.path.splitext(os.path.basename(source_path))[0] or "transcript"
    return stem, stem


def export_file_path(task: "FileTranscriptionTask", folder: str, extension: str) -> str:
    """Return the path in ``folder`` for a file a plugin writes about a task.

    ``extension`` includes the dot, e.g. ".docx". If another file already has the
    title of a URL import, the media id is added: "Title [id].docx". Files about
    local media replace the earlier file.
    """
    _title, stem = export_title_and_stem(task)
    path = os.path.join(folder, f"{stem}{extension}")

    media_id = getattr(task, "media_id", None)
    if getattr(task, "display_name", None) and media_id and os.path.exists(path):
        media_id = safe_filename_component(media_id, max_bytes=40)
        path = os.path.join(folder, f"{stem} [{media_id}]{extension}")
    return path


class ConfigFieldType(enum.Enum):
    """The kind of input control a config field maps to in the settings UI."""

    TEXT = "text"  # single line input
    TEXTAREA = "textarea"  # multi-line input
    BOOL = "bool"  # checkbox
    PASSWORD = "password"  # masked input with show toggle, stored in the keyring
    CHOICE = "choice"  # drop-down of ConfigField.choices (since 1.4.6)
    INTEGER = "integer"  # whole number spin box (since 1.4.6)
    FLOAT = "float"  # decimal number spin box (since 1.4.6)


@dataclass
class ConfigField:
    """A single configurable parameter exposed by a plugin.

    Used both for plugin settings (``PluginMetadata.config_fields``) and for
    the per-transcription options of a transcription engine
    (``TranscriptionEngine.options``).
    """

    key: str
    label: str
    type: ConfigFieldType = ConfigFieldType.TEXT
    default: Any = ""
    description: str = ""
    placeholder: str = ""
    # CHOICE: the (value, label) pairs to choose from. The value is stored.
    choices: List[Tuple[str, str]] = field(default_factory=list)
    # INTEGER / FLOAT: optional bounds and step of the spin box.
    minimum: Optional[float] = None
    maximum: Optional[float] = None
    step: Optional[float] = None
    # FLOAT: number of decimals shown.
    decimals: int = 2

    def coerce(self, value: Any) -> Any:
        """Convert a stored value (QSettings returns strings) to the field's type.

        Falls back to the default when the value cannot be converted or is not
        one of the choices.
        """
        if value is None:
            return self.default
        try:
            if self.type == ConfigFieldType.BOOL:
                return _coerce_bool(value)
            if self.type == ConfigFieldType.INTEGER:
                return int(float(value))
            if self.type == ConfigFieldType.FLOAT:
                return float(value)
            if self.type == ConfigFieldType.CHOICE:
                value = str(value)
                if self.choices and value not in [c[0] for c in self.choices]:
                    return self.default
                return value
        except (TypeError, ValueError):
            return self.default
        return value


def _coerce_bool(value) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.lower() in ("true", "1", "yes", "on")
    if isinstance(value, int):
        return value != 0
    return bool(value)


@dataclass
class PluginMetadata:
    """Static description of a plugin."""

    id: str
    name: str
    description: str = ""
    version: str = "1.0.0"
    pip_dependencies: List[str] = field(default_factory=list)
    config_fields: List[ConfigField] = field(default_factory=list)
    icon: str = ""


class PluginContext:
    """Controlled access to Buzz internals handed to each hook invocation."""

    def __init__(self, config: dict, transcription_service, settings, logger):
        # Resolved config values for this plugin, including secrets. Keyed by
        # ConfigField.key.
        self.config = config
        self.transcription_service = transcription_service
        self.settings = settings
        self.log = logger


class BuzzPlugin:
    """Base class for all plugins.

    Subclasses MUST set the ``metadata`` class attribute. All hooks are optional;
    the defaults are no-ops that leave the pipeline unchanged.
    """

    metadata: PluginMetadata

    def transcription_engines(self) -> List["TranscriptionEngine"]:
        """Return the transcription engines this plugin provides.

        Available since Buzz 1.4.6. Called when the plugin is loaded or
        enabled; return the same engine instances each time. The engines of
        enabled plugins are offered in the transcription dialogs.
        """
        return []

    def before_transcription(
        self, task: "FileTranscriptionTask", context: PluginContext
    ) -> Optional[str]:
        """Run before transcription, after any speech extraction.

        May process the source audio. Return a new file path to use for
        transcription, or ``None`` to leave ``task.file_path`` unchanged.
        Runs on the worker thread — do not touch the database or Qt.
        """
        return None

    def after_transcription(
        self,
        task: "FileTranscriptionTask",
        segments: List["Segment"],
        context: PluginContext,
    ) -> List["Segment"]:
        """Modify or replace the result segments before they are saved.

        Append ``{"key": "value"}`` dicts to a segment's ``metadata`` list to
        attach extra information to that row without changing or deleting its
        text. The transcription viewer shows it as a ``key: value`` tooltip.

        Must return a list of segments (return the input unchanged to do nothing).
        Runs on a background thread.
        """
        return segments

    def check_skip(
        self, task: "FileTranscriptionTask", context: PluginContext
    ) -> Optional[List["Segment"]]:
        """Return a list of segments to skip transcription (may be empty), or None to proceed.

        Runs on the worker thread. DB access via context.transcription_service is
        marshaled to the main thread by the host.
        """
        return None

    def on_complete(
        self,
        transcription_id,
        task: "FileTranscriptionTask",
        segments: List["Segment"],
        context: PluginContext,
    ) -> None:
        """Run after the transcription has been saved to the database.

        Use this for side effects keyed on the persisted transcription, e.g.
        writing notes or exporting a file. Runs on a background thread.
        """
        return None

    def on_viewer_closed(
        self,
        transcription: "Transcription",
        modified: bool,
        context: PluginContext,
    ) -> None:
        """Run after the user closes the transcription viewer of a transcript.

        Available since Buzz 1.4.6.

        ``transcription`` is the transcript's record as saved in the database
        when the viewer closed (name, notes, file, export formats, output
        folder, ...). ``modified`` is True if the transcript was changed while
        the viewer was open: segment text, timestamps, speakers or translations
        edited, or the speaker identification or resize tool saved its result
        over the transcript. Read the current segments with
        ``context.transcription_service.get_transcription_segments(
        transcription.id_as_uuid)``.

        Use this for side effects after the user is done editing, e.g.
        exporting the edited transcript. Runs on a background thread, or on
        the main thread while Buzz quits so the work is not cut short.
        """
        return None


# --- transcription engines (since Buzz 1.4.6) ---------------------------------


@dataclass
class EngineModel:
    """A model a transcription engine can run, shown in the model drop-down."""

    id: str  # stable id, stored in the user's settings and the transcription
    name: str  # label shown to the user
    description: str = ""  # tooltip


# A language is an ISO code ("en", "kk"). Buzz labels codes it knows; give a
# (code, label) pair for any other code or to override the label.
EngineLanguage = Union[str, Tuple[str, str]]


@dataclass
class TranscriptionRequest:
    """Everything an engine needs to transcribe one file or one live session.

    Built by Buzz from the options the user chose in the transcription dialog.
    """

    # The engine's model id the user chose (EngineModel.id), "" if the engine
    # has no models.
    model_id: str
    # What TranscriptionEngine.model_path returned (or download_model, if the
    # model had to be downloaded first).
    model_path: str
    # The chosen language code, or None for automatic detection.
    language: Optional[str]
    # "transcribe", or "translate" (to English) when the engine supports it.
    task: str = "transcribe"
    # Only filled when the engine sets supports_initial_prompt.
    initial_prompt: str = ""
    # Only True when the engine sets supports_word_level_timings and the user
    # asked for word-level timings: return one Segment per word then.
    word_level_timings: bool = False
    # Values of the engine's options (TranscriptionEngine.options), keyed by
    # ConfigField.key, already converted to the field's type.
    options: Dict[str, Any] = field(default_factory=dict)
    # File transcription only: the audio or video file to transcribe (after
    # speech extraction and before_transcription plugins), the transcription
    # id (pass it to buzz.metadata_cache.save_metadata) and the task itself.
    file_path: Optional[str] = None
    transcription_id: Optional[uuid.UUID] = None
    task_info: Optional["FileTranscriptionTask"] = None
    # Report progress as a fraction from 0.0 to 1.0. File transcription only.
    progress: Callable[[float], None] = lambda fraction: None
    # Returns True once the user canceled. Check it regularly and return early;
    # Buzz discards the result of a canceled transcription.
    is_canceled: Callable[[], bool] = lambda: False


class LiveTranscriptionSession:
    """A loaded model transcribing live recording audio, one chunk at a time.

    Returned by :meth:`TranscriptionEngine.start_live_session`. Both methods
    run on the live recording's worker thread.
    """

    def transcribe(self, samples: "np.ndarray", initial_prompt: str = "") -> str:
        """Transcribe a chunk of audio and return its text.

        ``samples`` is mono float32 audio at 16 kHz, a few seconds long.
        ``initial_prompt`` is the previous chunk's text when the engine supports
        initial prompts, so the model can carry context across chunks.
        """
        raise NotImplementedError

    def close(self) -> None:
        """Free the model. Called once when recording stops."""
        return None


class TranscriptionEngine:
    """A speech recognition engine provided by a plugin.

    Subclass it, set the class attributes and implement the methods that apply,
    then return an instance from :meth:`BuzzPlugin.transcription_engines`.

    Every method gets the plugin's :class:`PluginContext`, so engines can read
    the plugin's settings (``context.config``) and log (``context.log``).

    Threads: ``models``, ``languages``, ``options`` and ``model_path`` are
    mostly called on the **main thread** while the user picks options, but
    also from worker threads (e.g. when a transcription starts), so keep them
    fast (no downloads or model loading) and thread-safe. ``download_model``
    runs on a background thread, ``transcribe_file`` and the live session on
    worker threads. None of them may touch Qt widgets or the database.
    """

    # Stable id, unique within the plugin. Buzz stores the selection as
    # "<plugin id>/<engine id>".
    id: str = ""
    # Name shown in the "Model" drop-down, e.g. "GigaAM".
    name: str = ""
    description: str = ""

    # Where the engine is offered.
    supports_file_transcription: bool = True
    supports_live_transcription: bool = False
    # Shows the Task drop-down so the user can choose "Translate to English".
    supports_translation: bool = False
    # Enables the initial prompt in the advanced settings.
    supports_initial_prompt: bool = False
    # Enables the "Word-level timings" option of file transcription.
    supports_word_level_timings: bool = False
    # Adds "Detect Language" to the language drop-down; language is None then.
    supports_language_detection: bool = True

    def models(self, context: PluginContext) -> List[EngineModel]:
        """Models to choose from. Return an empty list to hide the model choice."""
        return []

    def languages(
        self, model_id: str, context: PluginContext
    ) -> Optional[Sequence[EngineLanguage]]:
        """Languages the model supports, or None to hide the language choice."""
        return None

    def options(self, model_id: str, context: PluginContext) -> List[ConfigField]:
        """Engine specific options shown in the transcription dialog.

        Buzz remembers the values the user chose per engine and passes them in
        ``TranscriptionRequest.options``. Return an empty list for none.
        """
        return []

    def model_path(self, model_id: str, context: PluginContext) -> Optional[str]:
        """Return the local path of the model if it is ready to use.

        Return None if the model has to be downloaded first: Buzz then calls
        :meth:`download_model` and shows its progress. Engines that need no
        local model (e.g. a web API) return "", the default.
        """
        return ""

    def download_model(
        self,
        model_id: str,
        context: PluginContext,
        progress: Callable[[int, int], None],
        is_canceled: Callable[[], bool],
    ) -> str:
        """Download the model and return the path to it.

        Report ``progress(downloaded_bytes, total_bytes)`` as it goes and stop
        early when ``is_canceled()`` returns True. Raise an exception with a
        user-readable message if the download fails. Runs on a background
        thread.
        """
        raise NotImplementedError(f"{self.name} cannot download models")

    def transcribe_file(
        self, request: TranscriptionRequest, context: PluginContext
    ) -> List["Segment"]:
        """Transcribe ``request.file_path`` and return its segments.

        Segment times are in milliseconds. Raise an exception with a
        user-readable message on failure. Runs on the transcription worker
        thread; Buzz then runs the after_transcription and on_complete hooks of
        all enabled plugins on the result, as for its own engines.
        """
        raise NotImplementedError(f"{self.name} does not support file transcription")

    def start_live_session(
        self, request: TranscriptionRequest, context: PluginContext
    ) -> LiveTranscriptionSession:
        """Load the model for live recording and return a session.

        Called once when recording starts, on the recording worker thread.
        Only called when ``supports_live_transcription`` is True.
        """
        raise NotImplementedError(f"{self.name} does not support live transcription")
