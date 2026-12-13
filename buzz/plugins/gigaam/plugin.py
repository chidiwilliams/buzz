"""GigaAM transcription engine plugin.

A worked example of a plugin that adds a speech recognition engine to Buzz
(available since Buzz 1.4.6). It adds "GigaAM" to the Model drop-down of the
file import, folder watch and live recording dialogs and shows how an engine:

- offers a model and downloads it on first use with progress and Cancel
  (``model_path`` / ``download_model``);
- offers its own list of languages, including automatic detection
  (``languages``);
- adds an engine specific option to the transcription dialog (``options``);
- reads plugin settings (``context.config``) from the Plugins dialog;
- transcribes files (``transcribe_file``), reporting progress and stopping
  when the user cancels, and live recordings (``start_live_session``);
- saves extra data in the metadata cache so other plugins can read it in their
  ``after_transcription`` / ``on_complete`` hooks.

GigaAM Multilingual-v2 runs on the CPU with ONNX Runtime and supports 21
languages, among them Bashkir, Tatar and Kazakh. It needs no extra pip
dependencies: ONNX Runtime, PyAV, SentencePiece, numpy and huggingface_hub
come with Buzz. The heavy modules are imported only when the engine runs.
"""

import os
from typing import List, Optional

from buzz.plugins.base import (
    BuzzPlugin,
    ConfigField,
    ConfigFieldType,
    EngineModel,
    LiveTranscriptionSession,
    PluginContext,
    PluginMetadata,
    TranscriptionEngine,
    TranscriptionRequest,
    import_plugin_module,
    plugin_gettext,
)

_ = plugin_gettext(__file__)

METADATA_NAME = "gigaam"  # metadata cache file, prefixed with the plugin id
DEFAULT_THREADS = 3


def _model_module():
    return import_plugin_module(__file__, "model")


def _runtime_module():
    return import_plugin_module(__file__, "runtime")


def _model_root() -> str:
    from buzz.model_loader import model_root_dir

    return model_root_dir


def _threads(context: PluginContext) -> int:
    try:
        return max(1, int(context.config.get("cpu_threads", DEFAULT_THREADS)))
    except (TypeError, ValueError):
        return DEFAULT_THREADS


class _GigaAMLiveSession(LiveTranscriptionSession):
    def __init__(self, model):
        self.model = model

    def transcribe(self, samples, initial_prompt: str = "") -> str:
        runtime = _runtime_module()
        max_samples = runtime.MODEL_MAX_SECONDS * runtime.SAMPLE_RATE
        texts = []
        # Live chunks are a few seconds long; split anything longer than the
        # model's 30 s window.
        for start in range(0, samples.size, max_samples):
            chunk = samples[start : start + max_samples]
            if chunk.any():
                text = self.model.transcribe(chunk)
                if text:
                    texts.append(text)
        return " ".join(texts)

    def close(self) -> None:
        self.model = None


class GigaAMEngine(TranscriptionEngine):
    id = "gigaam"
    name = "GigaAM"
    description = _(
        "GigaAM Multilingual-v2 speech recognition on the CPU. Supports 21 "
        "languages, including Bashkir, Tatar and Kazakh."
    )
    supports_file_transcription = True
    supports_live_transcription = True
    supports_translation = False
    supports_initial_prompt = False
    supports_word_level_timings = False
    supports_language_detection = True

    def models(self, context: PluginContext) -> List[EngineModel]:
        model = _model_module()
        return [
            EngineModel(
                id=model.MODEL_ID,
                name="Multilingual-v2",
                description=" ".join(
                    (
                        _("Multilingual-v2 (ONNX INT8, {size} MB)").format(
                            size=model.SIZE_MB
                        ),
                        _("Downloaded from Hugging Face on first use."),
                    )
                ),
            )
        ]

    def languages(self, model_id: str, context: PluginContext):
        from buzz.transcriber.transcriber import LANGUAGES

        # Buzz labels the codes it knows; Kyrgyz is not one of them.
        extra = {"ky": _("Kyrgyz")}
        languages = [
            (code, extra.get(code) or LANGUAGES.get(code, code).title())
            for code in _model_module().LANGUAGES
        ]
        return sorted(languages, key=lambda language: language[1])

    def options(self, model_id: str, context: PluginContext) -> List[ConfigField]:
        return [
            ConfigField(
                key="max_segment_seconds",
                label=_("Maximum segment length (seconds)"),
                type=ConfigFieldType.INTEGER,
                default=30,
                minimum=10,
                maximum=30,
                description=_(
                    "Audio is split at pauses into pieces of at most this length. "
                    "Shorter pieces give shorter subtitle lines."
                ),
            )
        ]

    def model_path(self, model_id: str, context: PluginContext) -> Optional[str]:
        return _model_module().cached_snapshot(_model_root())

    def download_model(self, model_id, context, progress, is_canceled) -> str:
        path = _model_module().download_snapshot(_model_root(), progress, is_canceled)
        if path is None:  # canceled; Buzz ignores the result
            return ""
        return path

    def _load(self, request: TranscriptionRequest, context: PluginContext):
        runtime = _runtime_module()
        if not request.model_path or not os.path.isdir(request.model_path):
            raise ValueError(_("The GigaAM model is not downloaded."))
        language = request.language
        if language == "kz":
            language = "kk"
        if language and language not in _model_module().LANGUAGES:
            # E.g. set by another plugin's before_transcription hook.
            context.log.warning(
                "GigaAM does not support language '%s', detecting it instead",
                language,
            )
            language = None
        return runtime.MultilingualRNNT(
            request.model_path, language, threads=_threads(context)
        )

    def transcribe_file(self, request: TranscriptionRequest, context: PluginContext):
        from buzz import metadata_cache

        if not request.file_path:
            raise ValueError(_("GigaAM requires an audio file."))
        if request.is_canceled():
            return []
        runtime = _runtime_module()
        request.progress(0.0)
        model = self._load(request, context)
        if request.is_canceled():
            return []

        max_seconds = request.options.get("max_segment_seconds", 30)
        segments, chunks = runtime.transcribe_file(
            request.file_path,
            model,
            max_seconds,
            request.progress,
            request.is_canceled,
        )
        if request.is_canceled():
            return []

        # Raw engine output for other plugins (see the metadata cache docs).
        if request.transcription_id is not None:
            metadata_cache.save_metadata(
                request.transcription_id,
                METADATA_NAME,
                {
                    "model": _model_module().REPO_ID,
                    "revision": _model_module().REVISION,
                    "language": request.language or "auto",
                    "max_segment_seconds": max_seconds,
                    "chunks": chunks,
                },
            )
        context.log.debug("GigaAM returned %d segments", len(segments))
        request.progress(1.0)
        return segments

    def start_live_session(self, request: TranscriptionRequest, context: PluginContext):
        return _GigaAMLiveSession(self._load(request, context))


class GigaAMPlugin(BuzzPlugin):
    metadata = PluginMetadata(
        id="gigaam",
        name=_("GigaAM speech recognition"),
        description=_(
            "Adds the GigaAM Multilingual-v2 engine to the Model list of file "
            "and live transcription. It runs on the CPU and supports 21 "
            "languages, including Bashkir, Tatar and Kazakh. The model (811 MB) "
            "is downloaded on first use."
        ),
        version="1.0.0",
        pip_dependencies=[],
        config_fields=[
            ConfigField(
                key="cpu_threads",
                label=_("CPU threads"),
                type=ConfigFieldType.INTEGER,
                default=DEFAULT_THREADS,
                minimum=1,
                maximum=64,
                description=_("Number of CPU threads GigaAM uses."),
            ),
        ],
    )

    def __init__(self):
        self._engines = [GigaAMEngine()]

    def transcription_engines(self) -> List[TranscriptionEngine]:
        return self._engines
