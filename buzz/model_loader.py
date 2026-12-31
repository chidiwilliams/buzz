import enum
import hashlib
import logging
import multiprocessing
import os
import queue
import shutil
import subprocess
import sys
import ssl
import time
import warnings
import platform

# Fix SSL certificate verification for bundled applications (macOS, Windows).
# This must be done before importing libraries that make HTTPS requests.
#
# Try truststore first: it injects the OS/system certificate store (Windows
# certificate store, macOS keychain) so corporate/enterprise proxy CAs are
# trusted automatically. Fall back to certifi for environments where the
# system store is sufficient but the bundled Python lacks its own CA bundle.
_truststore_available = False
try:
    import truststore
    truststore.inject_into_ssl()
    _truststore_available = True
    logging.debug("SSL: using system trust store via truststore")
except ImportError:
    pass
except Exception as e:
    logging.debug(f"SSL: truststore inject failed: {e}")

try:
    import certifi
    _certifi_ca_bundle = certifi.where()
    if not _truststore_available:
        os.environ.setdefault("REQUESTS_CA_BUNDLE", _certifi_ca_bundle)
        os.environ.setdefault("SSL_CERT_FILE", _certifi_ca_bundle)
        os.environ.setdefault("SSL_CERT_DIR", os.path.dirname(_certifi_ca_bundle))
        ssl._create_default_https_context = lambda: ssl.create_default_context(cafile=_certifi_ca_bundle)
except ImportError:
    _certifi_ca_bundle = None

import requests
import huggingface_hub
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Optional, List, Tuple

from PyQt6.QtCore import QObject, pyqtSignal, QRunnable
from platformdirs import user_cache_dir
from huggingface_hub.errors import LocalEntryNotFoundError

from buzz.locale import _

# Configure huggingface_hub HTTP backend.
# When truststore is active, a plain session inherits the patched SSL context.
# When falling back to certifi, explicitly set session.verify to the CA bundle.
try:
    from huggingface_hub import configure_http_backend

    def _hf_session_factory() -> requests.Session:
        session = requests.Session()
        if not _truststore_available and _certifi_ca_bundle is not None:
            session.verify = _certifi_ca_bundle
        return session

    configure_http_backend(backend_factory=_hf_session_factory)
except ImportError:
    pass
except Exception as e:
    logging.debug(f"Failed to configure huggingface_hub HTTP backend: {e}")

# On Windows, creating symlinks requires special privileges (Developer Mode or
# SeCreateSymbolicLinkPrivilege). Monkey-patch huggingface_hub to use file
# copying instead of symlinks to avoid [WinError 1314] errors.
if sys.platform == "win32":
    try:
        from huggingface_hub import file_download

        _original_create_symlink = file_download._create_symlink

        def _windows_create_symlink(src: Path, dst: Path, new_blob: bool = False) -> None:
            """Windows-compatible replacement that copies instead of symlinking."""
            src = Path(src)
            dst = Path(dst)

            # If dst already exists and is correct, skip
            if dst.exists():
                if dst.is_symlink():
                    # Existing symlink - leave it
                    return
                if dst.is_file():
                    # Check if it's the same file
                    if dst.stat().st_size == src.stat().st_size:
                        return

            dst.parent.mkdir(parents=True, exist_ok=True)

            # Try symlink first (works if Developer Mode is enabled)
            try:
                dst.unlink(missing_ok=True)
                os.symlink(src, dst)
                return
            except OSError:
                pass

            # Fallback: copy the file instead
            dst.unlink(missing_ok=True)
            shutil.copy2(src, dst)

        file_download._create_symlink = _windows_create_symlink
        logging.debug("Patched huggingface_hub to use file copying on Windows")
    except Exception as e:
        logging.warning(f"Failed to patch huggingface_hub for Windows: {e}")


model_root_dir = user_cache_dir("Buzz")
model_root_dir = os.path.join(model_root_dir, "models")
model_root_dir = os.getenv("BUZZ_MODEL_ROOT", model_root_dir)
os.makedirs(model_root_dir, exist_ok=True)

logging.debug("Model root directory: %s", model_root_dir)

DOWNLOAD_COMPLETE_MARKER = ".buzz_complete"

class WhisperModelSize(str, enum.Enum):
    TINY = "tiny"
    TINYEN = "tiny.en"
    BASE = "base"
    BASEEN = "base.en"
    SMALL = "small"
    SMALLEN = "small.en"
    MEDIUM = "medium"
    MEDIUMEN = "medium.en"
    LARGE = "large"
    LARGEV2 = "large-v2"
    LARGEV3 = "large-v3"
    LARGEV3TURBO = "large-v3-turbo"
    CUSTOM = "custom"
    LUMII = "lumii"

    def to_faster_whisper_model_size(self) -> str:
        if self == WhisperModelSize.LARGE:
            return "large-v1"
        return self.value

    def to_whisper_cpp_model_size(self) -> str:
        if self == WhisperModelSize.LARGE:
            return "large-v1"
        return self.value

    def __str__(self):
        return self.value.capitalize()

# Approximate expected file sizes for Whisper models (based on actual .pt file sizes)
WHISPER_MODEL_SIZES = {
    WhisperModelSize.TINY: 72 * 1024 * 1024,           # ~73 MB actual
    WhisperModelSize.TINYEN: 72 * 1024 * 1024,         # ~73 MB actual
    WhisperModelSize.BASE: 138 * 1024 * 1024,          # ~139 MB actual
    WhisperModelSize.BASEEN: 138 * 1024 * 1024,        # ~139 MB actual
    WhisperModelSize.SMALL: 460 * 1024 * 1024,         # ~462 MB actual
    WhisperModelSize.SMALLEN: 460 * 1024 * 1024,       # ~462 MB actual
    WhisperModelSize.MEDIUM: 1500 * 1024 * 1024,       # ~1.5 GB actual
    WhisperModelSize.MEDIUMEN: 1500 * 1024 * 1024,     # ~1.5 GB actual
    WhisperModelSize.LARGE: 2870 * 1024 * 1024,        # ~2.9 GB actual
    WhisperModelSize.LARGEV2: 2870 * 1024 * 1024,      # ~2.9 GB actual
    WhisperModelSize.LARGEV3: 2870 * 1024 * 1024,      # ~2.9 GB actual
    WhisperModelSize.LARGEV3TURBO: 1550 * 1024 * 1024, # ~1.6 GB actual (turbo is smaller)
}

def get_expected_whisper_model_size(size: WhisperModelSize) -> Optional[int]:
    """Get expected file size for a Whisper model without network request."""
    return WHISPER_MODEL_SIZES.get(size, None)

class ModelType(enum.Enum):
    WHISPER_CPP = "Whisper.cpp"
    HUGGING_FACE = "Hugging Face"
    FASTER_WHISPER = "Faster Whisper"
    WHISPER = "OpenAI Whisper"
    OPEN_AI_WHISPER_API = "OpenAI API"
    # A transcription engine provided by a plugin. Which one is stored in
    # TranscriptionModel.plugin_engine_id. Not listed with the built-in types:
    # the dialogs list each plugin engine by its own name instead.
    PLUGIN = "Plugin"

    @classmethod
    def _missing_(cls, value):
        # Migrate old stored values to new display names
        legacy_map = {
            "Whisper": cls.WHISPER,
            "OpenAI Whisper API": cls.OPEN_AI_WHISPER_API,
        }
        return legacy_map.get(value)

    @property
    def supports_initial_prompt(self):
        return self in (
            ModelType.WHISPER,
            ModelType.WHISPER_CPP,
            ModelType.OPEN_AI_WHISPER_API,
            ModelType.FASTER_WHISPER,
            ModelType.HUGGING_FACE,
        )

    def is_available(self):
        if self == ModelType.PLUGIN:
            return False
        if (
            # Hide Faster Whisper option on macOS x86_64
            # See: https://github.com/SYSTRAN/faster-whisper/issues/541
            (self == ModelType.FASTER_WHISPER
                and platform.system() == "Darwin" and platform.machine() == "x86_64")
        ):
            return False
        return True

    def is_manually_downloadable(self):
        return self in (
            ModelType.WHISPER,
            ModelType.WHISPER_CPP,
            ModelType.FASTER_WHISPER,
        )


HUGGING_FACE_MODEL_ALLOW_PATTERNS = [
    "model.safetensors",  # largest by size first
    "pytorch_model.bin",
    "model-*-of-*.safetensors",  # glob covers any number of shards (e.g. VibeVoice ASR has 8)
    "model.safetensors.index.json",
    "added_tokens.json",
    "chat_template.jinja",  # VibeVoice ASR ships its transcription prompt as a chat template
    "chat_template.json",
    "config.json",
    "generation_config.json",
    "merges.txt",
    "normalizer.json",
    "preprocessor_config.json",
    "processor_config.json",  # Parakeet transducers store the feature extractor config here
    "special_tokens_map.json",
    "tokenizer.json",
    "tokenizer_config.json",
    "vocab.json",
]

# ISO 639-1 to ISO 639-3 language code mapping for MMS models
ISO_639_1_TO_3 = {
    "en": "eng", "fr": "fra", "de": "deu", "es": "spa", "it": "ita",
    "pt": "por", "ru": "rus", "ja": "jpn", "ko": "kor", "zh": "cmn",
    "ar": "ara", "hi": "hin", "nl": "nld", "pl": "pol", "sv": "swe",
    "tr": "tur", "uk": "ukr", "vi": "vie", "cs": "ces", "da": "dan",
    "fi": "fin", "el": "ell", "he": "heb", "hu": "hun", "id": "ind",
    "ms": "zsm", "no": "nob", "ro": "ron", "sk": "slk", "th": "tha",
    "bg": "bul", "ca": "cat", "hr": "hrv", "lt": "lit", "lv": "lav",
    "sl": "slv", "et": "est", "sr": "srp", "tl": "tgl", "bn": "ben",
    "ta": "tam", "te": "tel", "mr": "mar", "gu": "guj", "kn": "kan",
    "ml": "mal", "pa": "pan", "ur": "urd", "fa": "pes", "sw": "swh",
    "af": "afr", "az": "azj", "be": "bel", "bs": "bos", "cy": "cym",
    "eo": "epo", "eu": "eus", "ga": "gle", "gl": "glg", "hy": "hye",
    "is": "isl", "ka": "kat", "kk": "kaz", "km": "khm", "lo": "lao",
    "mk": "mkd", "mn": "khk", "my": "mya", "ne": "npi", "si": "sin",
    "sq": "sqi", "uz": "uzn", "zu": "zul", "am": "amh", "jw": "jav",
    "la": "lat", "so": "som", "su": "sun", "tt": "tat", "yo": "yor",
}


def map_language_to_mms(language_code: str) -> str:
    """Convert ISO 639-1 code to ISO 639-3 code for MMS models.

    If the code is already 3 letters, returns it as-is.
    If the code is not found in the mapping, returns as-is.
    """
    if not language_code:
        return "eng"  # Default to English for MMS
    if len(language_code) == 3:
        return language_code  # Already ISO 639-3
    return ISO_639_1_TO_3.get(language_code, language_code)


def is_mms_model(model_id: str) -> bool:
    """Detect if a HuggingFace model is an MMS (Massively Multilingual Speech) model.

    Detection criteria:
    1. Model ID contains "mms-" (e.g., facebook/mms-1b-all)
    2. Model config has model_type == "wav2vec2" with adapter architecture
    """
    if not model_id:
        return False

    # Fast check: model ID pattern
    if "mms-" in model_id.lower():
        return True

    # For cached/downloaded models, check config.json
    try:
        import json
        config_path = huggingface_hub.hf_hub_download(
            model_id, "config.json", local_files_only=True, cache_dir=model_root_dir
        )
        with open(config_path) as f:
            config = json.load(f)
        # MMS models have model_type "wav2vec2" and use adapter architecture
        return (config.get("model_type") == "wav2vec2"
                and config.get("adapter_attn_dim") is not None)
    except Exception:
        return False


def is_parakeet_model(model_id: str) -> bool:
    """Detect if a HuggingFace model is a Parakeet transducer (TDT/RNN-T/CTC) model.

    Parakeet models are transducers, not Whisper-style seq2seq models, so they must
    be loaded with AutoModelForTDT/RNNT/CTC instead of AutoModelForSpeechSeq2Seq.

    Detection criteria:
    1. Model ID (or local cache path) contains "parakeet"
    2. Model config has a "parakeet_*" model_type
    """
    if not model_id:
        return False

    # Fast check: model ID / cache path pattern
    if "parakeet" in model_id.lower():
        return True

    # For cached/downloaded models, check config.json
    try:
        import json
        if os.path.isdir(model_id):
            config_path = os.path.join(model_id, "config.json")
        else:
            config_path = huggingface_hub.hf_hub_download(
                model_id, "config.json", local_files_only=True, cache_dir=model_root_dir
            )
        with open(config_path) as f:
            config = json.load(f)
        return str(config.get("model_type", "")).startswith("parakeet")
    except Exception:
        return False


def is_vibevoice_model(model_id: str) -> bool:
    """Detect if a HuggingFace model is a VibeVoice ASR model.

    VibeVoice ASR models (e.g. microsoft/VibeVoice-ASR-HF) are loaded with
    VibeVoiceAsrForConditionalGeneration and transcribed through the processor's
    chat-template based ``apply_transcription_request`` API rather than the
    standard Whisper seq2seq path.

    Detection criteria:
    1. Model ID (or local cache path) contains "vibevoice"
    2. Model config has a "vibevoice_*" model_type
    """
    if not model_id:
        return False

    # Fast check: model ID / cache path pattern
    if "vibevoice" in model_id.lower():
        return True

    # For cached/downloaded models, check config.json
    try:
        import json
        if os.path.isdir(model_id):
            config_path = os.path.join(model_id, "config.json")
        else:
            config_path = huggingface_hub.hf_hub_download(
                model_id, "config.json", local_files_only=True, cache_dir=model_root_dir
            )
        with open(config_path) as f:
            config = json.load(f)
        return str(config.get("model_type", "")).startswith("vibevoice")
    except Exception:
        return False


def is_qwen_asr_model(model_id: str) -> bool:
    """Detect if a HuggingFace model is a Qwen3 ASR model.

    Qwen3 ASR models (e.g. Qwen/Qwen3-ASR-1.7B-hf) are loaded with
    AutoModelForMultimodalLM and transcribed through the processor's chat-template
    based ``apply_transcription_request`` API rather than the standard Whisper
    seq2seq path.

    Detection criteria:
    1. Model ID (or local cache path) mentions both "qwen" and "asr"
    2. Model config has a "qwen*asr" model_type (e.g. "qwen3_asr")
    """
    if not model_id:
        return False

    # Fast check: model ID / cache path pattern
    lowered = model_id.lower()
    if "qwen" in lowered and "asr" in lowered:
        return True

    # For cached/downloaded models, check config.json
    try:
        import json
        if os.path.isdir(model_id):
            config_path = os.path.join(model_id, "config.json")
        else:
            config_path = huggingface_hub.hf_hub_download(
                model_id, "config.json", local_files_only=True, cache_dir=model_root_dir
            )
        with open(config_path) as f:
            config = json.load(f)
        model_type = str(config.get("model_type", "")).lower()
        return "qwen" in model_type and "asr" in model_type
    except Exception:
        return False


def is_fun_asr_model(model_id: str) -> bool:
    """Detect if a HuggingFace model is a FunASR model.

    FunASR models (e.g. FunAudioLLM/Fun-ASR-Nano-2512-hf) are loaded with
    AutoModelForSpeechSeq2Seq but, like Qwen3 ASR, are transcribed through the
    processor's chat-template based ``apply_transcription_request`` API rather
    than the standard Whisper pipeline.

    Detection criteria:
    1. Model ID (or local cache path) contains "fun-asr", "fun_asr" or "funasr"
    2. Model config has a "fun_asr*" model_type (e.g. "fun_asr_nano")
    """
    if not model_id:
        return False

    # Fast check: model ID / cache path pattern
    lowered = model_id.lower()
    if any(name in lowered for name in ("fun-asr", "fun_asr", "funasr")):
        return True

    # For cached/downloaded models, check config.json
    try:
        import json
        if os.path.isdir(model_id):
            config_path = os.path.join(model_id, "config.json")
        else:
            config_path = huggingface_hub.hf_hub_download(
                model_id, "config.json", local_files_only=True, cache_dir=model_root_dir
            )
        with open(config_path) as f:
            config = json.load(f)
        return str(config.get("model_type", "")).lower().startswith("fun_asr")
    except Exception:
        return False


def _snapshot_is_complete(snapshot_path: str) -> bool:
    return os.path.exists(os.path.join(snapshot_path, DOWNLOAD_COMPLETE_MARKER))


def get_downloaded_model_ids(*, native_asr: bool) -> list[str]:
    """List complete Hub models for the selected engine without contacting the Hub."""
    weights = (
        ("model.safetensors", "model.safetensors.index.json", "pytorch_model.bin")
        if native_asr else ("model.bin",)
    )
    model_ids = []
    for repo in Path(model_root_dir).glob("models--*"):
        model_id = repo.name.removeprefix("models--").replace("--", "/")
        try:
            # Resolve the current revision only. Older snapshots may still exist
            # after a model update or an interrupted download.
            config = huggingface_hub.try_to_load_from_cache(
                model_id, "config.json", cache_dir=model_root_dir
            )
            if not isinstance(config, str):
                continue
            snapshot = Path(config).parent
            if _snapshot_is_complete(str(snapshot)) and any(
                (snapshot / name).is_file() for name in weights
            ):
                model_ids.append(model_id)
        except (OSError, ValueError):
            logging.debug("Cannot read cached model %s", model_id, exc_info=True)
    return sorted(model_ids, key=str.casefold)


@dataclass()
class TranscriptionModel:
    # Class-level defaults for objects pickled into the settings by versions
    # that did not have these attributes yet. Not annotated, so that
    # @dataclass does not turn them into fields.
    plugin_engine_id = None
    plugin_model_id = None

    def __init__(
        self,
        model_type: ModelType = ModelType.WHISPER,
        whisper_model_size: Optional[WhisperModelSize] = WhisperModelSize.TINY,
        hugging_face_model_id: Optional[str] = "",
        custom_model_id: Optional[str] = None,
        plugin_engine_id: Optional[str] = None,
        plugin_model_id: Optional[str] = None,
    ):
        self.model_type = model_type
        self.whisper_model_size = whisper_model_size
        self.hugging_face_model_id = hugging_face_model_id
        # Identifies which registered Whisper.cpp custom model this refers to when
        # whisper_model_size is CUSTOM. None means the legacy single custom model,
        # so objects persisted by older versions keep working unchanged.
        self.custom_model_id = custom_model_id
        # ModelType.PLUGIN: the engine key ("<plugin id>/<engine id>") and the
        # engine's model id ("" for engines without a model choice).
        self.plugin_engine_id = plugin_engine_id
        self.plugin_model_id = plugin_model_id

    def plugin_engine(self):
        """Return the registered plugin engine of a PLUGIN model, or None."""
        if self.model_type != ModelType.PLUGIN:
            return None
        from buzz.plugins import engines

        return engines.get_engine(self.plugin_engine_id)

    def is_available(self) -> bool:
        if self.model_type == ModelType.PLUGIN:
            return self.plugin_engine() is not None
        return self.model_type.is_available()

    def __str__(self):
        match self.model_type:
            case ModelType.WHISPER:
                return f"OpenAI Whisper ({self.whisper_model_size})"
            case ModelType.WHISPER_CPP:
                return f"Whisper.cpp ({self.whisper_model_size})"
            case ModelType.HUGGING_FACE:
                return f"Hugging Face ({self.hugging_face_model_id})"
            case ModelType.FASTER_WHISPER:
                return f"Faster Whisper ({self.whisper_model_size})"
            case ModelType.OPEN_AI_WHISPER_API:
                return "OpenAI API"
            case ModelType.PLUGIN:
                registered = self.plugin_engine()
                name = registered.name if registered else (self.plugin_engine_id or "")
                model_id = self.plugin_model_id or ""
                if not model_id:
                    return name
                model_name = registered.model_name(model_id) if registered else model_id
                return f"{name} ({model_name})"
            case _:
                raise Exception("Unknown model type")

    def is_deletable(self):
        if (self.model_type == ModelType.WHISPER_CPP
                and self.whisper_model_size == WhisperModelSize.CUSTOM
                and getattr(self, "custom_model_id", None)):
            # The registry entry can be removed even if the model file is gone.
            return True

        return (
            self.model_type == ModelType.WHISPER
            or self.model_type == ModelType.WHISPER_CPP
            or self.model_type == ModelType.FASTER_WHISPER
        ) and self.get_local_model_path() is not None

    def open_file_location(self):
        model_path = self.get_local_model_path()

        if (self.model_type == ModelType.HUGGING_FACE
                or self.model_type == ModelType.FASTER_WHISPER):
            model_path = os.path.dirname(model_path)

        if model_path is None:
            return
        self.open_path(path=os.path.dirname(model_path))

    @staticmethod
    def default():
        default_type_env = os.getenv("BUZZ_DEFAULT_MODEL_TYPE")
        default_size_env = os.getenv("BUZZ_DEFAULT_MODEL_SIZE")

        if default_type_env:
            try:
                model_type = ModelType(default_type_env)
            except ValueError:
                logging.warning("Unknown BUZZ_DEFAULT_MODEL_TYPE=%r, using default", default_type_env)
                model_type = next(mt for mt in ModelType if mt.is_available())
        else:
            model_type = next(mt for mt in ModelType if mt.is_available())

        if default_size_env:
            try:
                model_size = WhisperModelSize(default_size_env)
            except ValueError:
                logging.warning("Unknown BUZZ_DEFAULT_MODEL_SIZE=%r, using default", default_size_env)
                model_size = WhisperModelSize.TINY
        else:
            model_size = WhisperModelSize.TINY

        return TranscriptionModel(model_type=model_type, whisper_model_size=model_size)

    @staticmethod
    def open_path(path: str):
        if sys.platform == "win32":
            os.startfile(path)
        else:
            opener = "open" if sys.platform == "darwin" else "xdg-open"
            subprocess.call([opener, path])

    def delete_local_file(self):
        model_path = self.get_local_model_path()

        if self.model_type in (ModelType.HUGGING_FACE,
                               ModelType.FASTER_WHISPER):
            # Go up two directories to get the huggingface cache root for this model
            # Structure: models--repo--name/snapshots/xxx/files
            model_path = os.path.dirname(os.path.dirname(model_path))

            logging.debug("Deleting model directory: %s", model_path)

            shutil.rmtree(model_path, ignore_errors=True)
            return

        if self.model_type == ModelType.WHISPER_CPP:
            if self.whisper_model_size == WhisperModelSize.CUSTOM:
                from buzz.settings.whisper_cpp_custom_models import remove_custom_model

                custom_model_id = getattr(self, "custom_model_id", None)
                # Only delete the file if Buzz owns it (i.e. it lives inside the
                # model root, either the legacy file or one downloaded by Buzz).
                # A model the user registered from their own location is left in
                # place; we just remove it from the registry.
                buzz_owns_file = (
                    model_path is not None
                    and os.path.normcase(os.path.abspath(model_path)).startswith(
                        os.path.normcase(os.path.abspath(model_root_dir))
                    )
                )
                if buzz_owns_file and os.path.isfile(model_path):
                    logging.debug("Deleting model file: %s", model_path)
                    os.remove(model_path)
                if custom_model_id:
                    remove_custom_model(custom_model_id)
            else:
                # Non-custom models are downloaded via huggingface_hub.
                # Multiple models share the same repo directory, so we only delete
                # the specific model files, not the entire directory.
                logging.debug("Deleting model file: %s", model_path)
                os.remove(model_path)

                # Also delete CoreML files if they exist (.mlmodelc.zip and extracted directory)
                model_dir = os.path.dirname(model_path)
                model_name = self.whisper_model_size.to_whisper_cpp_model_size()
                coreml_zip = os.path.join(model_dir, f"ggml-{model_name}-encoder.mlmodelc.zip")
                coreml_dir = os.path.join(model_dir, f"ggml-{model_name}-encoder.mlmodelc")

                if os.path.exists(coreml_zip):
                    logging.debug("Deleting CoreML zip: %s", coreml_zip)
                    os.remove(coreml_zip)
                if os.path.exists(coreml_dir):
                    logging.debug("Deleting CoreML directory: %s", coreml_dir)
                    shutil.rmtree(coreml_dir, ignore_errors=True)
            return

        logging.debug("Deleting model file: %s", model_path)
        os.remove(model_path)

    def get_local_model_path(self) -> Optional[str]:
        if self.model_type == ModelType.WHISPER_CPP:
            file_path = get_whisper_cpp_file_path(
                size=self.whisper_model_size,
                custom_model_id=getattr(self, "custom_model_id", None),
            )
            if not file_path or not os.path.exists(file_path) or not os.path.isfile(file_path):
                return None
            if self.whisper_model_size != WhisperModelSize.CUSTOM:
                if not _snapshot_is_complete(os.path.dirname(file_path)):
                    return None
            return file_path

        if self.model_type == ModelType.WHISPER:
            file_path = get_whisper_file_path(size=self.whisper_model_size)
            if not os.path.exists(file_path) or not os.path.isfile(file_path):
                return None
            
            file_size = os.path.getsize(file_path)

            expected_size = get_expected_whisper_model_size(self.whisper_model_size)

            if expected_size is not None:
                if file_size < expected_size * 0.95: # Allow 5% tolerance for file system differences
                    return None
                return file_path
            else: 
                # For unknown model size            
                if file_size < 50 * 1024 * 1024:
                    return None
                
                return file_path                

        if self.model_type == ModelType.FASTER_WHISPER:
            try:
                snapshot_path = download_faster_whisper_model(
                    model=self, local_files_only=True
                )
            except (ValueError, FileNotFoundError):
                return None
            if not _snapshot_is_complete(snapshot_path):
                return None
            return snapshot_path

        if self.model_type == ModelType.OPEN_AI_WHISPER_API:
            return ""

        if self.model_type == ModelType.PLUGIN:
            registered = self.plugin_engine()
            if registered is None:
                # ModelDownloader reports that the engine is not available.
                return None
            try:
                return registered.engine.model_path(
                    self.plugin_model_id or "", registered.context()
                )
            except Exception:
                logging.exception("Engine '%s' model_path failed", registered.key)
                return None

        if self.model_type == ModelType.HUGGING_FACE:
            try:
                snapshot_path = huggingface_hub.snapshot_download(
                    self.hugging_face_model_id,
                    allow_patterns=HUGGING_FACE_MODEL_ALLOW_PATTERNS,
                    local_files_only=True,
                    cache_dir=model_root_dir,
                    etag_timeout=60
                )
            except (ValueError, FileNotFoundError):
                return None
            if not _snapshot_is_complete(snapshot_path):
                return None
            return snapshot_path

        raise Exception("Unknown model type")


WHISPER_CPP_REPO_ID = "ggerganov/whisper.cpp"
WHISPER_CPP_LUMII_REPO_ID = "AiLab-IMCS-UL/whisper-large-v3-lv-late-cv19"
WHISPER_CPP_LUMII_MAC_REPO_ID = "RaivisDejus/whisper.cpp-lv"

# Not every size has a q8_0 build published, so use the closest available one.
# None means no quantized build exists and the full model is used instead.
# https://huggingface.co/ggerganov/whisper.cpp/discussions/32
WHISPER_CPP_QUANTIZED_SUFFIXES = {
    WhisperModelSize.LARGE: None,  # large-v1 has no quantized build
    WhisperModelSize.LARGEV3: "-q5_0",
}
DEFAULT_WHISPER_CPP_QUANTIZED_SUFFIX = "-q8_0"


def is_coreml_supported() -> bool:
    return platform.system() == "Darwin" and platform.machine() == "arm64"


def get_whisper_cpp_model_names(
        size: WhisperModelSize,
        coreml_supported: bool,
) -> Tuple[str, str, str]:
    """Resolve where a Whisper.cpp model is hosted and how its files are named.

    Returns the repo id, the name of the model file to download and the base
    name used for the CoreML encoder. The CoreML encoder is never quantized, so
    its name can differ from the model file name.
    """
    repo_id = WHISPER_CPP_REPO_ID
    model_name = size.to_whisper_cpp_model_size()

    if size == WhisperModelSize.LUMII:
        if coreml_supported:
            # Only this repo has the CoreML encoder for the Latvian model
            return WHISPER_CPP_LUMII_MAC_REPO_ID, "lumii", "lumii"

        repo_id = WHISPER_CPP_LUMII_REPO_ID
        model_name = "model"

    coreml_name = model_name

    reduce_gpu_memory = os.getenv("BUZZ_REDUCE_GPU_MEMORY", "false") != "false"
    if reduce_gpu_memory:
        suffix = WHISPER_CPP_QUANTIZED_SUFFIXES.get(
            size, DEFAULT_WHISPER_CPP_QUANTIZED_SUFFIX)
        if suffix is None:
            logging.debug("No quantized Whisper.cpp build for %s, using full model", size)
        else:
            model_name = model_name + suffix

    return repo_id, model_name, coreml_name


WHISPER_CPP_CUSTOM_MODELS_DIR = "custom"


def get_whisper_cpp_custom_model_path(custom_model_id: str) -> str:
    """Default download destination for a custom Whisper.cpp model file."""
    return os.path.join(
        model_root_dir, WHISPER_CPP_CUSTOM_MODELS_DIR, f"{custom_model_id}.bin"
    )


def get_whisper_cpp_file_path(
    size: WhisperModelSize, custom_model_id: Optional[str] = None
) -> str:
    if size == WhisperModelSize.CUSTOM:
        if custom_model_id:
            from buzz.settings.whisper_cpp_custom_models import get_custom_model

            model = get_custom_model(model_root_dir, custom_model_id)
            return model.path if model is not None else ""
        # No id: the legacy single custom model at its historical fixed path.
        return os.path.join(model_root_dir, f"ggml-model-whisper-custom.bin")

    repo_id, model_name, _ = get_whisper_cpp_model_names(
        size, coreml_supported=is_coreml_supported())

    model_filename = f"ggml-{model_name}.bin"

    try:
        model_path = huggingface_hub.snapshot_download(
            repo_id=repo_id,
            allow_patterns=[model_filename],
            local_files_only=True,
            cache_dir=model_root_dir,
            etag_timeout=60
        )

        return os.path.join(model_path, model_filename)
    except LocalEntryNotFoundError:
        return ''


def get_whisper_file_path(size: WhisperModelSize) -> str:
    root_dir = os.path.join(model_root_dir, "whisper")

    if size == WhisperModelSize.CUSTOM:
        return os.path.join(root_dir, "custom")

    import whisper  # imports torch, so keep it out of app startup

    url = whisper._MODELS[size.value]
    return os.path.join(root_dir, os.path.basename(url))


SNAPSHOT_DOWNLOAD_ATTEMPTS = 3
SNAPSHOT_DOWNLOAD_RETRY_DELAY = 5  # seconds, doubled after each failed attempt

MODEL_DOWNLOAD_ATTEMPTS = 3
MODEL_DOWNLOAD_RETRY_DELAY = 5  # seconds, doubled after each failed attempt


def _is_retryable_download_error(exc: requests.RequestException) -> bool:
    """Dropped connections, timeouts and server errors are worth retrying; a 404 is not."""
    response = getattr(exc, "response", None)
    if response is None:
        return True
    return response.status_code == 429 or response.status_code >= 500


def _snapshot_download_worker(result_queue, repo_id, allow_patterns, cache_dir, etag_timeout, max_workers):
    """Runs snapshot_download in a child process so it can be killed on cancel.

    Transient Hub failures (dropped connections, rate limits) surface as
    LocalEntryNotFoundError or HfHubHTTPError and are retried; already
    downloaded files stay in the cache, so a retry only fetches what is missing.
    """
    last_error = None

    for attempt in range(SNAPSHOT_DOWNLOAD_ATTEMPTS):
        try:
            result = huggingface_hub.snapshot_download(
                repo_id,
                allow_patterns=allow_patterns,
                cache_dir=cache_dir,
                etag_timeout=etag_timeout,
                max_workers=max_workers,
            )
            result_queue.put(('ok', result))
            return
        except (LocalEntryNotFoundError,
                huggingface_hub.errors.HfHubHTTPError,
                requests.RequestException) as exc:
            last_error = exc
            if attempt < SNAPSHOT_DOWNLOAD_ATTEMPTS - 1:
                delay = SNAPSHOT_DOWNLOAD_RETRY_DELAY * (2 ** attempt)
                logging.warning(
                    "Download of %s failed (attempt %s/%s): %s. Retrying in %ss",
                    repo_id, attempt + 1, SNAPSHOT_DOWNLOAD_ATTEMPTS, exc, delay,
                )
                time.sleep(delay)
        except Exception as exc:
            result_queue.put(('error', str(exc)))
            return

    result_queue.put(('error', str(last_error)))


def download_from_huggingface(
        repo_id: str,
        allow_patterns: List[str],
        progress: pyqtSignal(tuple),
        on_process=None,
):
    progress.emit((0, 100))

    # On Windows, parallel downloads cause lock contention with huggingface_hub's
    # file-based locking, leading to downloads appearing stuck.
    # Use a single worker on Windows to avoid this issue.
    max_workers = 1 if sys.platform == "win32" else 8

    result_queue = multiprocessing.Queue()
    proc = multiprocessing.Process(
        target=_snapshot_download_worker,
        args=(result_queue, repo_id, allow_patterns, model_root_dir, 60, max_workers),
        daemon=True,
    )
    if on_process is not None:
        on_process(proc)
    proc.start()

    # Read the result from the queue BEFORE joining. On Windows the queue's
    # feeder thread may not have flushed the result to the underlying pipe by
    # the time join() returns, so a get_nowait() right after join() can raise
    # queue.Empty even on a successful download. Blocking on get() (while the
    # process is alive) avoids that race.
    result = None
    while True:
        try:
            result = result_queue.get(timeout=1)
            break
        except queue.Empty:
            if not proc.is_alive():
                # Process exited; make one last attempt to drain the queue.
                try:
                    result = result_queue.get_nowait()
                except queue.Empty:
                    result = None
                break

    proc.join()

    if result is None:
        logging.error("snapshot_download subprocess produced no result (exitcode=%s)", proc.exitcode)
        return ""

    status, model_root = result
    if status != 'ok':
        logging.error("snapshot_download subprocess error: %s", model_root)
        return ""

    try:
        open(os.path.join(model_root, DOWNLOAD_COMPLETE_MARKER), "w").close()
    except OSError:
        pass

    return model_root


def download_faster_whisper_model(
    model: TranscriptionModel, local_files_only=False, progress: pyqtSignal(tuple) = None,
    on_process=None,
):
    size = model.whisper_model_size.to_faster_whisper_model_size()
    custom_repo_id = model.hugging_face_model_id

    if size == WhisperModelSize.CUSTOM and custom_repo_id == "":
        raise ValueError("Custom model id is not provided")

    if size == WhisperModelSize.CUSTOM:
        repo_id = custom_repo_id
    # Replicating models from faster-whisper code https://github.com/SYSTRAN/faster-whisper/blob/master/faster_whisper/utils.py#L29
    elif size == WhisperModelSize.LARGEV3TURBO:
        repo_id = "mobiuslabsgmbh/faster-whisper-large-v3-turbo"
    else:
        repo_id = "Systran/faster-whisper-%s" % size

    allow_patterns = [
        "model.bin",  # largest by size first
        "pytorch_model.bin",  # possible alternative model filename
        "config.json",
        "preprocessor_config.json",
        "tokenizer.json",
        "vocabulary.*",
    ]

    if local_files_only:
        return huggingface_hub.snapshot_download(
            repo_id,
            allow_patterns=allow_patterns,
            local_files_only=True,
            cache_dir=model_root_dir,
            etag_timeout=60
        )

    return download_from_huggingface(
        repo_id,
        allow_patterns=allow_patterns,
        progress=progress,
        on_process=on_process,
    )


class ModelDownloader(QRunnable):
    class Signals(QObject):
        finished = pyqtSignal(str)
        progress = pyqtSignal(tuple)  # (current, total)
        error = pyqtSignal(str)

    def __init__(self, model: TranscriptionModel, custom_model_url: Optional[str] = None):
        super().__init__()

        self.is_coreml_supported = is_coreml_supported()
        self.signals = self.Signals()
        self.model = model
        self.stopped = False
        self.custom_model_url = custom_model_url
        self._download_process: Optional[multiprocessing.Process] = None

    def _register_process(self, proc: multiprocessing.Process):
        self._download_process = proc

    def _download_whisper_cpp(self) -> None:
        if self.custom_model_url:
            url = self.custom_model_url
            file_path = get_whisper_cpp_file_path(
                size=self.model.whisper_model_size,
                custom_model_id=getattr(self.model, "custom_model_id", None),
            )
            self.download_model_to_path(url=url, file_path=file_path)
            return

        if self.model.whisper_model_size == WhisperModelSize.CUSTOM:
            self.signals.error.emit(_("Custom model URL is not provided"))
            return

        repo_id, model_name, coreml_name = get_whisper_cpp_model_names(
            self.model.whisper_model_size,
            coreml_supported=self.is_coreml_supported,
        )

        whisper_cpp_model_files = [
            f"ggml-{model_name}.bin",
            "README.md"
        ]

        if self.is_coreml_supported:
            whisper_cpp_model_files = [
                f"ggml-{model_name}.bin",
                f"ggml-{coreml_name}-encoder.mlmodelc.zip",
                "README.md"
            ]

        model_path = download_from_huggingface(
            repo_id=repo_id,
            allow_patterns=whisper_cpp_model_files,
            progress=self.signals.progress,
            on_process=self._register_process,
        )

        if self.stopped:
            return

        if self.is_coreml_supported:
            import tempfile

            target_dir = os.path.join(model_path, f"ggml-{coreml_name}-encoder.mlmodelc")
            zip_path = os.path.join(model_path, f"ggml-{coreml_name}-encoder.mlmodelc.zip")

            if os.path.exists(target_dir):
                shutil.rmtree(target_dir)

            with tempfile.TemporaryDirectory() as temp_dir:
                with zipfile.ZipFile(zip_path, 'r') as zip_ref:
                    zip_ref.extractall(temp_dir)

                macosx_path = os.path.join(temp_dir, "__MACOSX")
                if os.path.exists(macosx_path):
                    shutil.rmtree(macosx_path)

                temp_contents = os.listdir(temp_dir)
                if len(temp_contents) == 1 and os.path.isdir(os.path.join(temp_dir, temp_contents[0])):
                    nested_dir = os.path.join(temp_dir, temp_contents[0])
                    shutil.move(nested_dir, target_dir)
                else:
                    os.makedirs(target_dir, exist_ok=True)
                    for item in temp_contents:
                        src = os.path.join(temp_dir, item)
                        dst = os.path.join(target_dir, item)
                        if os.path.isdir(src):
                            shutil.copytree(src, dst)
                        else:
                            shutil.copy2(src, dst)

        self.signals.finished.emit(os.path.join(
            model_path, f"ggml-{model_name}.bin"))

    def _download_whisper(self) -> None:
        import whisper

        url = whisper._MODELS[self.model.whisper_model_size.value]
        file_path = get_whisper_file_path(
            size=self.model.whisper_model_size)
        expected_sha256 = url.split("/")[-2]
        self.download_model_to_path(
            url=url, file_path=file_path, expected_sha256=expected_sha256
        )

    def _download_faster_whisper(self) -> None:
        model_path = download_faster_whisper_model(
            model=self.model,
            progress=self.signals.progress,
            on_process=self._register_process,
        )

        if self.stopped:
            return

        if model_path == "":
            self.signals.error.emit(_("Error"))
            return

        self.signals.finished.emit(model_path)

    def _download_hugging_face(self) -> None:
        model_path = download_from_huggingface(
            self.model.hugging_face_model_id,
            allow_patterns=HUGGING_FACE_MODEL_ALLOW_PATTERNS,
            progress=self.signals.progress,
            on_process=self._register_process,
        )

        if self.stopped:
            return

        if model_path == "":
            self.signals.error.emit(_("Error"))
            return

        self.signals.finished.emit(model_path)

    def _download_openai_whisper_api(self) -> None:
        self.signals.finished.emit("")

    def _download_plugin(self) -> None:
        from buzz.plugins import engines

        registered = self.model.plugin_engine()
        if registered is None:
            self.signals.error.emit(
                engines.engine_unavailable_message(self.model.plugin_engine_id)
            )
            return

        def progress(current: int, total: int) -> None:
            self.signals.progress.emit((current, total))

        try:
            model_path = registered.engine.download_model(
                self.model.plugin_model_id or "",
                registered.context(),
                progress,
                lambda: self.stopped,
            )
        except Exception as exc:
            logging.exception("Engine '%s' model download failed", registered.key)
            if not self.stopped:
                self.signals.error.emit(str(exc) or _("Error"))
            return

        if self.stopped:
            return
        self.signals.finished.emit(model_path or "")

    def run(self) -> None:
        logging.debug("Downloading model: %s, %s", self.model,
                      self.model.hugging_face_model_id)

        if self.model.model_type == ModelType.WHISPER_CPP:
            self._download_whisper_cpp()
        elif self.model.model_type == ModelType.WHISPER:
            self._download_whisper()
        elif self.model.model_type == ModelType.FASTER_WHISPER:
            self._download_faster_whisper()
        elif self.model.model_type == ModelType.HUGGING_FACE:
            self._download_hugging_face()
        elif self.model.model_type == ModelType.OPEN_AI_WHISPER_API:
            self._download_openai_whisper_api()
        elif self.model.model_type == ModelType.PLUGIN:
            self._download_plugin()
        else:
            raise Exception("Invalid model type: " + self.model.model_type.value)

    def download_model_to_path(
        self, url: str, file_path: str, expected_sha256: Optional[str] = None
    ):
        try:
            downloaded = self.download_model(url, file_path, expected_sha256)
            if downloaded:
                self.signals.finished.emit(file_path)
        except requests.RequestException as e:
            self.signals.error.emit(_("A connection error occurred"))
            if not self.stopped and "timeout" not in str(e).lower():
                if os.path.exists(file_path):
                    os.remove(file_path)
            logging.exception("")
        except Exception as exc:
            self.signals.error.emit(str(exc))
            if not self.stopped:
                if os.path.exists(file_path):
                    os.remove(file_path)
                logging.exception(exc)

    def _prepare_resume_download(
        self, url: str, file_path: str, expected_sha256: Optional[str]
    ) -> tuple[int, str, bool]:
        resume_from = 0
        file_mode = "wb"

        if not os.path.isfile(file_path):
            return resume_from, file_mode, False

        file_size = os.path.getsize(file_path)

        if expected_sha256 is not None:
            try:
                head_response = requests.head(url, timeout=5, allow_redirects=True)
                expected_size = int(head_response.headers.get("Content-Length", 0))

                if expected_size > 0:
                    if file_size < expected_size:
                        resume_from = file_size
                        file_mode = "ab"
                        logging.debug(
                            f"File incomplete ({file_size}/{expected_size} bytes), resuming from byte {resume_from}"
                        )
                    elif file_size == expected_size:
                        try:
                            sha256_hash = hashlib.sha256()
                            with open(file_path, "rb") as f:
                                for chunk in iter(lambda: f.read(8192), b""):
                                    sha256_hash.update(chunk)
                            model_sha256 = sha256_hash.hexdigest()
                            if model_sha256 == expected_sha256:
                                logging.debug("Model already downloaded and verified")
                                return resume_from, file_mode, True
                            else:
                                warnings.warn(
                                    f"{file_path} exists, but the SHA256 checksum does not match; re-downloading the file"
                                )
                                os.remove(file_path)
                        except Exception as e:
                            logging.warning(f"Error checking existing file: {e}")
                            os.remove(file_path)
                    else:
                        warnings.warn(
                            f"File size ({file_size}) exceeds expected size ({expected_size}), re-downloading"
                        )
                        os.remove(file_path)
                else:
                    if file_size < 10 * 1024 * 1024:
                        resume_from = file_size
                        file_mode = "ab"
                        logging.debug(f"Resuming download from byte {resume_from}")
                    else:
                        try:
                            sha256_hash = hashlib.sha256()
                            with open(file_path, "rb") as f:
                                for chunk in iter(lambda: f.read(8192), b""):
                                    sha256_hash.update(chunk)
                            model_sha256 = sha256_hash.hexdigest()
                            if model_sha256 == expected_sha256:
                                logging.debug("Model already downloaded and verified")
                                return resume_from, file_mode, True
                            else:
                                warnings.warn("SHA256 mismatch, re-downloading")
                                os.remove(file_path)
                        except Exception as e:
                            logging.warning(f"Error verifying file: {e}")
                            os.remove(file_path)
            except Exception as e:
                logging.debug(f"Could not get expected file size: {e}, using threshold")
                if file_size < 10 * 1024 * 1024:
                    resume_from = file_size
                    file_mode = "ab"
                    logging.debug(f"Resuming from byte {resume_from}")
        else:
            if file_size > 0:
                resume_from = file_size
                file_mode = "ab"
                logging.debug(f"Resuming download from byte {resume_from}")

        return resume_from, file_mode, False

    def _check_range_support(self, url: str) -> bool:
        try:
            head_resp = requests.head(url, timeout=10, allow_redirects=True)
            accept_ranges = head_resp.headers.get("Accept-Ranges", "").lower()
            if accept_ranges != "bytes":
                logging.debug("Server doesn't support Range requests, starting from beginning")
                return False
            return True
        except requests.RequestException as e:
            logging.debug(f"HEAD request failed, starting fresh: {e}")
            return False

    def _stream_download(
        self, url: str, file_path: str, resume_from: int, file_mode: str,
        supports_range: bool,
    ) -> bool:
        headers = {}
        if resume_from > 0 and supports_range:
            headers["Range"] = f"bytes={resume_from}-"

        temp_file_path = None
        if resume_from == 0:
            temp_file_path = file_path + ".downloading"
            if os.path.exists(temp_file_path):
                try:
                    os.remove(temp_file_path)
                except OSError:
                    pass
            download_path = temp_file_path
        else:
            download_path = file_path

        try:
            with requests.get(url, stream=True, timeout=30, headers=headers) as source:
                source.raise_for_status()

                if resume_from > 0:
                    if source.status_code == 206:
                        logging.debug(
                            f"Server supports resume, continuing from byte {resume_from}")
                        content_range = source.headers.get("Content-Range", "")
                        if "/" in content_range:
                            total_size = int(content_range.split("/")[-1])
                        else:
                            total_size = resume_from + int(source.headers.get("Content-Length", 0))
                        current = resume_from
                    else:
                        logging.debug("Server returned 200 instead of 206, starting fresh")
                        resume_from = 0
                        file_mode = "wb"
                        temp_file_path = file_path + ".downloading"
                        download_path = temp_file_path
                        total_size = float(source.headers.get("Content-Length", 0))
                        current = 0.0
                else:
                    total_size = float(source.headers.get("Content-Length", 0))
                    current = 0.0

                self.signals.progress.emit((current, total_size))

                with open(download_path, file_mode) as output:
                    for chunk in source.iter_content(chunk_size=8192):
                        if self.stopped:
                            return False
                        output.write(chunk)
                        current += len(chunk)
                        self.signals.progress.emit((current, total_size))

                if temp_file_path and os.path.exists(temp_file_path):
                    if os.path.exists(file_path):
                        os.remove(file_path)
                    shutil.move(temp_file_path, file_path)

        except Exception:
            if temp_file_path and os.path.exists(temp_file_path):
                try:
                    os.remove(temp_file_path)
                except OSError:
                    pass
            raise

        return True

    def _verify_sha256(self, file_path: str, expected_sha256: Optional[str]) -> None:
        if expected_sha256 is None:
            return
        sha256_hash = hashlib.sha256()
        with open(file_path, "rb") as f:
            for chunk in iter(lambda: f.read(8192), b""):
                sha256_hash.update(chunk)
        if sha256_hash.hexdigest() != expected_sha256:
            try:
                os.remove(file_path)
            except OSError as e:
                logging.warning(f"Failed to delete corrupted model file: {e}")
            raise RuntimeError(
                "Model has been downloaded but the SHA256 checksum does not match. Please retry loading the "
                "model."
            )

    def _download_attempt(
        self, url: str, file_path: str, expected_sha256: Optional[str]
    ) -> str:
        """One try at downloading `url`, resuming whatever earlier tries left on disk.

        Returns "downloaded", "verified" when the file on disk was already
        complete and checked, or "cancelled". The resume point is re-read from
        disk every time, as a failed try may have appended to the file first.
        """
        resume_from, file_mode, already_downloaded = self._prepare_resume_download(
            url, file_path, expected_sha256,
        )
        if already_downloaded:
            return "verified"

        if resume_from > 0:
            supports_range = self._check_range_support(url)
            if not supports_range:
                resume_from = 0
                file_mode = "wb"
        else:
            supports_range = False

        if not self._stream_download(url, file_path, resume_from, file_mode, supports_range):
            return "cancelled"
        return "downloaded"

    def _wait_unless_stopped(self, seconds: float) -> bool:
        """Sleep for `seconds`, returning False early if the download was cancelled."""
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            if self.stopped:
                return False
            time.sleep(min(0.2, deadline - time.monotonic()))
        return not self.stopped

    def download_model(
        self, url: str, file_path: str, expected_sha256: Optional[str]
    ) -> bool:
        logging.debug(f"Downloading model from {url} to {file_path}")

        os.makedirs(os.path.dirname(file_path), exist_ok=True)

        if os.path.exists(file_path) and not os.path.isfile(file_path):
            raise RuntimeError(f"{file_path} exists and is not a regular file")

        for attempt in range(MODEL_DOWNLOAD_ATTEMPTS):
            try:
                outcome = self._download_attempt(url, file_path, expected_sha256)
                if outcome == "cancelled":
                    return False
                if outcome == "verified":
                    return True
                break
            except requests.RequestException as exc:
                if (
                    self.stopped
                    or attempt == MODEL_DOWNLOAD_ATTEMPTS - 1
                    or not _is_retryable_download_error(exc)
                ):
                    raise
                delay = MODEL_DOWNLOAD_RETRY_DELAY * (2 ** attempt)
                logging.warning(
                    "Download of %s failed (attempt %s/%s): %s. Retrying in %ss",
                    url, attempt + 1, MODEL_DOWNLOAD_ATTEMPTS, exc, delay,
                )
                if not self._wait_unless_stopped(delay):
                    return False

        self._verify_sha256(file_path, expected_sha256)

        logging.debug("Downloaded model")
        return True

    def cancel(self):
        self.stopped = True
        if self._download_process is not None and self._download_process.is_alive():
            self._download_process.terminate()
            self._download_process = None
