"""
Registry of the transcription engines provided by enabled plugins.

The :class:`~buzz.plugins.manager.PluginManager` fills the registry with the
engines of enabled plugins. The rest of Buzz (model loading, the transcription
queue, live recording and the transcription dialogs) looks engines up here by
their key, ``"<plugin id>/<engine id>"``, which is what
``TranscriptionModel.plugin_engine_id`` stores.

This module must not import Qt widgets: it is used from worker threads too.
"""

import json
import logging
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Tuple

from buzz.plugins.base import (
    BuzzPlugin,
    ConfigField,
    PluginContext,
    TranscriptionEngine,
    TranscriptionRequest,
)

logger = logging.getLogger(__name__)

KEY_SEPARATOR = "/"
_OPTIONS_GROUP = "plugins/engine_options"


def engine_key(plugin_id: str, engine_id: str) -> str:
    return f"{plugin_id}{KEY_SEPARATOR}{engine_id}"


@dataclass
class RegisteredEngine:
    key: str
    plugin_id: str
    engine: TranscriptionEngine
    context_factory: Callable[[], PluginContext]
    # Model names by id, for the tasks table, which formats every row on
    # every repaint. Refreshed when the plugins are reloaded.
    _model_names: Dict[str, str] = field(default_factory=dict, repr=False)

    @property
    def name(self) -> str:
        return self.engine.name or self.engine.id

    def context(self) -> PluginContext:
        return self.context_factory()

    # Engine methods are plugin code: never let a failure break the dialogs.
    def models(self) -> list:
        try:
            return list(self.engine.models(self.context()) or [])
        except Exception as exc:
            logger.error("Engine '%s' models() failed: %s", self.key, exc, exc_info=True)
            return []

    def languages(self, model_id: str) -> Optional[List[Tuple[str, str]]]:
        """Return the model's languages as (code, label) pairs, or None."""
        try:
            languages = self.engine.languages(model_id, self.context())
        except Exception as exc:
            logger.error(
                "Engine '%s' languages() failed: %s", self.key, exc, exc_info=True
            )
            return None
        if languages is None:
            return None

        from buzz.transcriber.transcriber import LANGUAGES

        result = []
        for language in languages:
            if isinstance(language, (tuple, list)):
                code, label = str(language[0]), str(language[1])
            else:
                code = str(language)
                label = LANGUAGES.get(code, code).title() if code in LANGUAGES else code
            result.append((code, label))
        return result

    def options(self, model_id: str) -> List[ConfigField]:
        try:
            return list(self.engine.options(model_id, self.context()) or [])
        except Exception as exc:
            logger.error("Engine '%s' options() failed: %s", self.key, exc, exc_info=True)
            return []

    def model_name(self, model_id: str) -> str:
        if model_id not in self._model_names:
            names = {model.id: model.name for model in self.models()}
            self._model_names.update(names)
            self._model_names.setdefault(model_id, model_id)
        return self._model_names[model_id]


_engines: Dict[str, RegisteredEngine] = {}


def set_plugin_engines(
    plugins: List[BuzzPlugin], context_factory: Callable[[BuzzPlugin], PluginContext]
) -> None:
    """Replace the registry with the engines of ``plugins`` (the enabled ones)."""
    engines: Dict[str, RegisteredEngine] = {}
    for plugin in plugins:
        try:
            plugin_engines = list(plugin.transcription_engines() or [])
        except Exception as exc:
            logger.error(
                "Plugin '%s' transcription_engines failed: %s",
                plugin.metadata.id,
                exc,
                exc_info=True,
            )
            continue
        for engine in plugin_engines:
            if not isinstance(engine, TranscriptionEngine) or not engine.id:
                logger.warning(
                    "Plugin '%s' returned an invalid transcription engine %r",
                    plugin.metadata.id,
                    engine,
                )
                continue
            key = engine_key(plugin.metadata.id, engine.id)
            if key in engines:
                logger.warning("Duplicate transcription engine '%s', skipping", key)
                continue
            engines[key] = RegisteredEngine(
                key=key,
                plugin_id=plugin.metadata.id,
                engine=engine,
                context_factory=lambda plugin=plugin: context_factory(plugin),
            )
    _engines.clear()
    _engines.update(engines)


def clear() -> None:
    _engines.clear()


def get_engine(key: Optional[str]) -> Optional[RegisteredEngine]:
    if not key:
        return None
    return _engines.get(key)


def list_engines(live: bool = False) -> List[RegisteredEngine]:
    """Engines for file transcription, or for live recording when ``live``."""
    return [
        registered
        for registered in _engines.values()
        if (
            registered.engine.supports_live_transcription
            if live
            else registered.engine.supports_file_transcription
        )
    ]


# --- remembered option values -------------------------------------------------


def _qsettings():
    from buzz.settings.settings import Settings

    return Settings().settings


def load_saved_options(key: str) -> Dict[str, Any]:
    """Return the option values last chosen for an engine (unconverted)."""
    raw = _qsettings().value(f"{_OPTIONS_GROUP}/{key}", "")
    if not raw:
        return {}
    try:
        values = json.loads(raw)
    except (TypeError, ValueError):
        return {}
    return values if isinstance(values, dict) else {}


def save_options(key: str, values: Dict[str, Any]) -> None:
    """Remember the option values chosen for an engine.

    Values of other models' options are kept, so switching models does not
    forget them.
    """
    stored = load_saved_options(key)
    stored.update(values)
    qsettings = _qsettings()
    qsettings.setValue(f"{_OPTIONS_GROUP}/{key}", json.dumps(stored))
    qsettings.sync()


def remove_saved_options(plugin_id: str) -> None:
    qsettings = _qsettings()
    qsettings.remove(f"{_OPTIONS_GROUP}/{plugin_id}")
    qsettings.sync()


def resolve_options(
    registered: RegisteredEngine,
    model_id: str,
    values: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Return a value for every option of the model, converted to its type.

    ``values`` take precedence, then the remembered values, then the defaults.
    Keys that are not options of the model are dropped.
    """
    saved = load_saved_options(registered.key)
    values = values or {}
    resolved = {}
    for option in registered.options(model_id):
        if option.key in values:
            raw = values[option.key]
        else:
            raw = saved.get(option.key, option.default)
        resolved[option.key] = option.coerce(raw)
    return resolved


def build_request(
    registered: RegisteredEngine,
    transcription_options,
    model_path: str,
    **kwargs,
) -> TranscriptionRequest:
    """Build the request for an engine from Buzz's TranscriptionOptions."""
    engine = registered.engine
    model_id = getattr(transcription_options.model, "plugin_model_id", None) or ""
    task = transcription_options.task.value if engine.supports_translation else "transcribe"
    return TranscriptionRequest(
        model_id=model_id,
        model_path=model_path or "",
        language=transcription_options.language or None,
        task=task,
        initial_prompt=(
            transcription_options.initial_prompt
            if engine.supports_initial_prompt
            else ""
        ),
        word_level_timings=bool(
            engine.supports_word_level_timings
            and transcription_options.word_level_timings
        ),
        options=resolve_options(
            registered,
            model_id,
            getattr(transcription_options, "plugin_options", None),
        ),
        **kwargs,
    )


def engine_unavailable_message(key: Optional[str]) -> str:
    from buzz.locale import _

    plugin_id = (key or "").split(KEY_SEPARATOR, 1)[0]
    return _(
        "The transcription engine is not available. "
        "Enable the plugin '{plugin}' in Help > Plugins."
    ).format(plugin=plugin_id)
