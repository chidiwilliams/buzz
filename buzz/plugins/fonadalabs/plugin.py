"""FonadaLabs Kapture 3.1 transcription engine for Buzz 1.4.6+."""

from buzz.plugins.base import (
    BuzzPlugin,
    ConfigField,
    ConfigFieldType,
    EngineModel,
    LiveTranscriptionSession,
    PluginMetadata,
    TranscriptionEngine,
    import_plugin_module,
    plugin_gettext,
)

_ = plugin_gettext(__file__)
LANGUAGES = ("bn", "en", "gu", "hi", "kn", "ml", "mr", "or", "pa", "ta", "te")


def _runtime():
    return import_plugin_module(__file__, "runtime")


class FonadaLiveSession(LiveTranscriptionSession):
    def __init__(self, key, language, options):
        self.key = key
        self.language = language
        self.options = options
        self.request_state = {"next_at": 0.0}

    def transcribe(self, samples, initial_prompt=""):
        if not samples.size:
            return ""
        runtime = _runtime()
        texts = []
        for start in range(0, samples.size, runtime.MAX_SAMPLES):
            result = runtime.transcribe_samples(
                samples[start : start + runtime.MAX_SAMPLES],
                self.key,
                self.language,
                self.options,
                request_state=self.request_state,
            )
            if result["text"].strip():
                texts.append(result["text"].strip())
        return " ".join(texts)

    def close(self):
        self.key = ""


class FonadaEngine(TranscriptionEngine):
    id = "kapture"
    name = "FonadaLabs Kapture 3.1"
    description = _(
        "Cloud speech recognition for Indian languages. Meeting audio is sent to FonadaLabs."
    )
    supports_file_transcription = True
    supports_live_transcription = True
    supports_language_detection = True

    def models(self, context):
        return [EngineModel(id="kapture_v3_1", name="Kapture 3.1")]

    def languages(self, model_id, context):
        return list(LANGUAGES)

    def options(self, model_id, context):
        return [
            ConfigField(
                key="mode",
                label=_("Transcription mode"),
                type=ConfigFieldType.CHOICE,
                default="native",
                choices=[("native", _("Native script")), ("codemix", _("Code-mix"))],
            ),
            ConfigField(key="hotwords", label=_("Hot words (comma-separated)")),
            ConfigField(
                key="hotword_boost",
                label=_("Hot word boost"),
                type=ConfigFieldType.INTEGER,
                default=3,
                minimum=0,
                maximum=20,
            ),
            ConfigField(
                key="fallback_language", label=_("Fallback language for auto detection")
            ),
        ]

    def _settings(self, request, context):
        key = str(context.config.get("api_key") or "").strip()
        if not key:
            raise ValueError(
                _("Enter a FonadaLabs API key in Help → Plugins settings.")
            )
        if request.model_id != "kapture_v3_1":
            raise ValueError(_("Unsupported FonadaLabs model."))
        # Fonada v3 requires a concrete language_id; it does not accept auto.
        language = request.language or "en"
        options = dict(request.options)
        _runtime().validate_options(language, options)
        return key, language, options

    def transcribe_file(self, request, context):
        if not request.file_path:
            raise ValueError(_("Choose an audio file to transcribe."))
        if request.is_canceled():
            return []
        key, language, options = self._settings(request, context)
        return _runtime().transcribe_file(request, key, language, options)

    def start_live_session(self, request, context):
        key, language, options = self._settings(request, context)
        return FonadaLiveSession(key, language, options)


class FonadaLabsPlugin(BuzzPlugin):
    metadata = PluginMetadata(
        id="fonadalabs",
        name=_("FonadaLabs speech recognition"),
        description=_(
            "Adds cloud transcription with Kapture 3.1. Audio is uploaded to FonadaLabs."
        ),
        config_fields=[
            ConfigField(
                key="api_key",
                label=_("FonadaLabs API key"),
                type=ConfigFieldType.PASSWORD,
            ),
        ],
    )

    def __init__(self):
        self._engines = [FonadaEngine()]

    def transcription_engines(self):
        return self._engines
