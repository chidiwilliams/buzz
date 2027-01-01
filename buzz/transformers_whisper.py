import os
import sys
import platform
from collections import Counter
import numpy as np

# Preload CUDA libraries before importing torch
from buzz import cuda_setup  # noqa: F401

import torch
import requests
from buzz.transcriber.cuda_device import cuda_works
from typing import Union
from transformers import AutoModelForSpeechSeq2Seq, AutoProcessor, pipeline, BitsAndBytesConfig
from transformers.pipelines import AutomaticSpeechRecognitionPipeline
from transformers.pipelines.audio_utils import ffmpeg_read
from transformers.pipelines.automatic_speech_recognition import is_torchaudio_available

from buzz import whisper_audio
from buzz.model_loader import (
    is_mms_model,
    is_parakeet_model,
    is_vibevoice_model,
    is_qwen_asr_model,
    is_fun_asr_model,
    map_language_to_mms,
)


def load_audio_input(audio: Union[str, np.ndarray], sampling_rate: int) -> np.ndarray:
    """Decode an audio/video file into a mono float32 array at `sampling_rate`.

    transformers' `ffmpeg_read` pipes the whole file to ffmpeg over stdin, which
    ffmpeg cannot seek. MP4/M4A files that keep their `moov` atom at the end of
    the file (anything not written with `-movflags +faststart`) are therefore
    rejected as "not in the correct format or is malformed", even though they are
    valid. Decoding from the file path instead lets ffmpeg seek and handles them.
    """
    if not isinstance(audio, str):
        return audio

    return whisper_audio.load_audio(audio, sampling_rate)


def is_intel_mac() -> bool:
    """Check if running on Intel Mac (x86_64)."""
    return sys.platform == 'darwin' and platform.machine() == 'x86_64'


def is_peft_model(model_id: str) -> bool:
    """Check if model is a PEFT model based on model ID containing '-peft'."""
    return "-peft" in model_id.lower()


class PipelineWithProgress(AutomaticSpeechRecognitionPipeline):  # pragma: no cover
    def __init__(self, *args, **kwargs):
        # Language token of each chunk, Whisper detects them separately
        self._language_ids = Counter()
        super().__init__(*args, **kwargs)

    def _forward(self, model_inputs, **kwargs):
        # The pipeline's own `return_language` also puts the language token before
        # the text tokens, but not before their timestamps, which shifts the word
        # timings. Only take the language from here.
        if self.type == "seq2seq_whisper":
            kwargs["return_language"] = True
        outputs = super()._forward(model_inputs, **kwargs)
        language_id = outputs.pop("lang_id", None)
        if language_id is not None:
            self._language_ids[int(language_id)] += 1
        return outputs

    def detected_language(self):
        """Code of the language most chunks are in, or None if unknown."""
        if not self._language_ids:
            return None
        language_id = self._language_ids.most_common(1)[0][0]
        for token, token_id in self.model.generation_config.lang_to_id.items():
            if token_id == language_id:
                return token.strip("<|>")
        return None

    # Copy of transformers `AutomaticSpeechRecognitionPipeline.chunk_iter` method with custom progress output
    @staticmethod
    def chunk_iter(inputs, feature_extractor, chunk_len, stride_left, stride_right, dtype=None):
        inputs_len = inputs.shape[0]
        step = chunk_len - stride_left - stride_right
        for chunk_start_idx in range(0, inputs_len, step):

            # Buzz will print progress to stderr
            progress = int((chunk_start_idx / inputs_len) * 100)
            sys.stderr.write(f"{progress}%\n")

            chunk_end_idx = chunk_start_idx + chunk_len
            chunk = inputs[chunk_start_idx:chunk_end_idx]
            # return_attention_mask is required for precise word-level timestamps
            # (transformers 5.x warns and degrades timestamps without it)
            processed = feature_extractor(
                chunk,
                sampling_rate=feature_extractor.sampling_rate,
                return_tensors="pt",
                return_attention_mask=True,
            )
            if dtype is not None:
                processed = processed.to(dtype=dtype)
            _stride_left = 0 if chunk_start_idx == 0 else stride_left
            is_last = chunk_end_idx >= inputs_len
            _stride_right = 0 if is_last else stride_right

            chunk_len = chunk.shape[0]
            stride = (chunk_len, _stride_left, _stride_right)
            if chunk.shape[0] > _stride_left:
                yield {"is_last": is_last, "stride": stride, **processed}
            if is_last:
                break

    # Copy of transformers `AutomaticSpeechRecognitionPipeline.preprocess` method with call to custom `chunk_iter`
    def _load_audio_from_source(self, inputs):
        if isinstance(inputs, str):
            if inputs.startswith("http://") or inputs.startswith("https://"):
                inputs = requests.get(inputs).content
            else:
                # Decode from the path, not from bytes over stdin, so that
                # non-faststart MP4/M4A files load. See `load_audio_input`.
                return load_audio_input(inputs, self.feature_extractor.sampling_rate)

        if isinstance(inputs, bytes):
            inputs = ffmpeg_read(inputs, self.feature_extractor.sampling_rate)

        return inputs

    def _process_dict_input(self, inputs):
        stride = inputs.pop("stride", None)
        if not ("sampling_rate" in inputs and ("raw" in inputs or "array" in inputs)):
            raise ValueError(
                "When passing a dictionary to AutomaticSpeechRecognitionPipeline, the dict needs to contain a "
                '"raw" key containing the numpy array representing the audio and a "sampling_rate" key, '
                "containing the sampling_rate associated with that array"
            )

        _inputs = inputs.pop("raw", None)
        if _inputs is None:
            inputs.pop("path", None)
            _inputs = inputs.pop("array", None)
        in_sampling_rate = inputs.pop("sampling_rate")
        extra = inputs
        inputs = _inputs
        if in_sampling_rate != self.feature_extractor.sampling_rate:
            if is_torchaudio_available():
                from torchaudio import functional as F
            else:
                raise ImportError(
                    "torchaudio is required to resample audio samples in AutomaticSpeechRecognitionPipeline. "
                    "The torchaudio package can be installed through: `pip install torchaudio`."
                )

            inputs = F.resample(
                torch.from_numpy(inputs), in_sampling_rate, self.feature_extractor.sampling_rate
            ).numpy()
            ratio = self.feature_extractor.sampling_rate / in_sampling_rate
        else:
            ratio = 1
        if stride is not None:
            if stride[0] + stride[1] > inputs.shape[0]:
                raise ValueError("Stride is too large for input")

            stride = (inputs.shape[0], int(round(stride[0] * ratio)), int(round(stride[1] * ratio)))
        return inputs, stride, extra

    def _process_non_chunked(self, inputs, stride, extra):
        if self.type == "seq2seq_whisper" and inputs.shape[0] > self.feature_extractor.n_samples:
            processed = self.feature_extractor(
                inputs,
                sampling_rate=self.feature_extractor.sampling_rate,
                truncation=False,
                padding="longest",
                return_tensors="pt",
                return_attention_mask=True,
            )
        else:
            processed = self.feature_extractor(
                inputs,
                sampling_rate=self.feature_extractor.sampling_rate,
                return_tensors="pt",
                return_attention_mask=True,
            )
        if self.dtype is not None:
            processed = processed.to(dtype=self.dtype)
        if stride is not None:
            if self.type == "seq2seq":
                raise ValueError("Stride is only usable with CTC models, try removing it !")

            processed["stride"] = stride
        yield {"is_last": True, **processed, **extra}

    def preprocess(self, inputs, chunk_length_s=0, stride_length_s=None):
        inputs = self._load_audio_from_source(inputs)

        stride = None
        extra = {}
        if isinstance(inputs, dict):
            inputs, stride, extra = self._process_dict_input(inputs)

        if not isinstance(inputs, np.ndarray):
            raise TypeError(f"We expect a numpy ndarray as input, got `{type(inputs)}`")
        if len(inputs.shape) != 1:
            raise ValueError("We expect a single channel audio input for AutomaticSpeechRecognitionPipeline")

        if chunk_length_s:
            if stride_length_s is None:
                stride_length_s = chunk_length_s / 6

            if isinstance(stride_length_s, (int, float)):
                stride_length_s = [stride_length_s, stride_length_s]

            align_to = getattr(self.model.config, "inputs_to_logits_ratio", 1)
            chunk_len = int(round(chunk_length_s * self.feature_extractor.sampling_rate / align_to) * align_to)
            stride_left = int(round(stride_length_s[0] * self.feature_extractor.sampling_rate / align_to) * align_to)
            stride_right = int(round(stride_length_s[1] * self.feature_extractor.sampling_rate / align_to) * align_to)

            if chunk_len < stride_left + stride_right:
                raise ValueError("Chunk length must be superior to stride length")

            for item in self.chunk_iter(
                inputs, self.feature_extractor, chunk_len, stride_left, stride_right, self.dtype
            ):
                yield {**item, **extra}
        else:
            yield from self._process_non_chunked(inputs, stride, extra)


class TransformersTranscriber:
    """Unified transcriber for HuggingFace models (Whisper and MMS)."""

    def __init__(self, model_id: str):
        self.model_id = model_id
        self._is_mms = is_mms_model(model_id)
        self._is_parakeet = is_parakeet_model(model_id)
        self._is_vibevoice = is_vibevoice_model(model_id)
        self._is_qwen_asr = is_qwen_asr_model(model_id)
        self._is_fun_asr = is_fun_asr_model(model_id)
        self._is_peft = is_peft_model(model_id)

    @property
    def is_mms_model(self) -> bool:
        """Returns True if this is an MMS model."""
        return self._is_mms

    @property
    def is_parakeet_model(self) -> bool:
        """Returns True if this is a Parakeet transducer model."""
        return self._is_parakeet

    @property
    def is_vibevoice_model(self) -> bool:
        """Returns True if this is a VibeVoice ASR model."""
        return self._is_vibevoice

    @property
    def is_qwen_asr_model(self) -> bool:
        """Returns True if this is a Qwen3 ASR model."""
        return self._is_qwen_asr

    @property
    def is_fun_asr_model(self) -> bool:
        """Returns True if this is a FunASR model."""
        return self._is_fun_asr

    @property
    def is_peft_model(self) -> bool:
        """Returns True if this is a PEFT model."""
        return self._is_peft

    def transcribe(
        self,
        audio: Union[str, np.ndarray],
        language: str | None,
        task: str,
        word_timestamps: bool = False,
        initial_prompt: str = "",
    ):
        """Transcribe audio using a Whisper, MMS, Parakeet, VibeVoice, Qwen3 ASR or FunASR model."""
        if self._is_mms:
            return self._transcribe_mms(audio, language or "eng")
        elif self._is_parakeet:
            return self._transcribe_parakeet(audio)
        elif self._is_vibevoice:
            return self._transcribe_vibevoice(audio, initial_prompt)
        elif self._is_qwen_asr:
            return self._transcribe_qwen(audio, language)
        elif self._is_fun_asr:
            return self._transcribe_fun_asr(audio, language, initial_prompt)
        else:
            return self._transcribe_whisper(audio, language, task, word_timestamps, initial_prompt)

    @staticmethod
    def _get_prompt_ids(processor, initial_prompt: str):
        """Build prompt token IDs for Whisper, bypassing the special-token validation
        in get_prompt_ids() that fails for some fine-tuned models (e.g. NbAiLab/nb-whisper-*)
        whose vocabularies contain tokens that collide with Whisper special token IDs."""
        # generate() in generation_whisper.py expects a 1D tensor and does
        # prompt_ids[None].repeat(batch_size, 1) internally, so we must not
        # include a batch dimension here.
        try:
            return processor.get_prompt_ids(initial_prompt, return_tensors="pt").squeeze(0)
        except ValueError:
            pass

        # Fallback: tokenize directly and filter out any special tokens, then
        # prepend <|startofprev|> manually — same logic as get_prompt_ids but
        # without raising on collisions (happens with some fine-tuned models
        # such as NbAiLab/nb-whisper-* whose vocab overlaps special token IDs).
        token_ids = processor.tokenizer(initial_prompt, add_special_tokens=False).input_ids
        special_ids = set(processor.tokenizer.all_special_ids)
        token_ids = [tid for tid in token_ids if tid not in special_ids]
        startofprev_id = processor.tokenizer.convert_tokens_to_ids("<|startofprev|>")
        return torch.tensor([startofprev_id] + token_ids, dtype=torch.long)

    def _transcribe_whisper(
        self,
        audio: Union[str, np.ndarray],
        language: str | None,
        task: str,
        word_timestamps: bool = False,
        initial_prompt: str = "",
    ):
        """Transcribe using Whisper model."""
        force_cpu = os.getenv("BUZZ_FORCE_CPU", "false")
        use_cuda = cuda_works() and force_cpu == "false"
        device = "cuda" if use_cuda else "cpu"
        torch_dtype = torch.float16 if use_cuda else torch.float32

        # Check if this is a PEFT model
        if is_peft_model(self.model_id):
            model, processor, use_8bit = self._load_peft_model(device, torch_dtype)
        else:
            use_safetensors = True
            if os.path.isdir(self.model_id):
                safetensors_files = [f for f in os.listdir(self.model_id) if f.endswith(".safetensors")]
                use_safetensors = len(safetensors_files) > 0

            # Check if user wants reduced GPU memory usage (8-bit quantization)
            # Skip on Intel Macs as bitsandbytes is not available there
            reduce_gpu_memory = os.getenv("BUZZ_REDUCE_GPU_MEMORY", "false") != "false"
            use_8bit = False
            if device == "cuda" and reduce_gpu_memory and not is_intel_mac():
                try:
                    import bitsandbytes  # noqa: F401
                    use_8bit = True
                    print("Using 8-bit quantization for reduced GPU memory usage")
                except ImportError:
                    print("bitsandbytes not available, using standard precision")

            if use_8bit:
                quantization_config = BitsAndBytesConfig(load_in_8bit=True)
                model = AutoModelForSpeechSeq2Seq.from_pretrained(
                    self.model_id,
                    quantization_config=quantization_config,
                    device_map="auto",
                    use_safetensors=use_safetensors
                )
            else:
                model = AutoModelForSpeechSeq2Seq.from_pretrained(
                    self.model_id, dtype=torch_dtype, low_cpu_mem_usage=True, use_safetensors=use_safetensors
                )
                model.to(device)

            model.generation_config.language = language

            processor = AutoProcessor.from_pretrained(self.model_id)

        # transformers 5.x deprecates passing generation params alongside a
        # generation_config in the same call; set them on the config instead.
        model.generation_config.no_repeat_ngram_size = 3
        model.generation_config.repetition_penalty = 1.2

        if getattr(model.generation_config, "is_multilingual", True):
            generate_kwargs = {
                "language": language,
                "task": task,
            }
        else:
            # English-only models (e.g. openai/whisper-tiny.en) have no language or
            # task tokens, generate() raises if either is set
            model.generation_config.language = None
            generate_kwargs = {}
        if initial_prompt:
            generate_kwargs["prompt_ids"] = self._get_prompt_ids(processor, initial_prompt)

        pipeline_kwargs = {
            "task": "automatic-speech-recognition",
            "pipeline_class": PipelineWithProgress,
            "generate_kwargs": generate_kwargs,
            "model": model,
            "tokenizer": processor.tokenizer,
            "feature_extractor": processor.feature_extractor,
            # pipeline has built in chunking, works faster, but we loose progress output
            # needed for word level timestamps, otherwise there is huge RAM usage on longer audios
            "chunk_length_s": 30 if word_timestamps else None,
            # chunk_length_s is intentional for seq2seq; suppress the experimental
            # notice emitted by _sanitize_parameters at construction time
            "ignore_warning": True,
            # transformers 5.x renamed the pipeline `torch_dtype` kwarg to `dtype`
            "dtype": torch_dtype,
        }
        if not use_8bit:
            pipeline_kwargs["device"] = device
        pipe = pipeline(**pipeline_kwargs)

        transcript = pipe(
            audio,
            return_timestamps="word" if word_timestamps else True,
        )

        segments = []
        for chunk in transcript['chunks']:
            start, end = chunk['timestamp']
            text = chunk['text']

            # Last segment may not have an end timestamp
            if start is None:
                start = 0
            if end is None:
                end = start + 0.1

            if end > start and text.strip() != "":
                segments.append({
                    "start": 0 if start is None else start,
                    "end": 0 if end is None else end,
                    "text": text if word_timestamps else text.strip(),
                    "translation": ""
                })

        return {
            "text": transcript['text'],
            "language": language or pipe.detected_language(),
            "segments": segments,
        }

    def _load_peft_model(self, device: str, torch_dtype):
        """Load a PEFT (Parameter-Efficient Fine-Tuning) model.

        PEFT models require loading the base model first, then applying the adapter.
        The base model path is extracted from the PEFT config.

        Returns:
            Tuple of (model, processor, use_8bit)
        """
        from peft import PeftModel, PeftConfig
        from transformers import WhisperForConditionalGeneration, WhisperFeatureExtractor, WhisperTokenizer

        print(f"Loading PEFT model: {self.model_id}")

        # Get the PEFT model ID (handle both local paths and repo IDs)
        peft_model_id = self._get_peft_repo_id()

        # Load PEFT config to get base model path
        peft_config = PeftConfig.from_pretrained(peft_model_id)
        base_model_path = peft_config.base_model_name_or_path
        print(f"PEFT base model: {base_model_path}")

        # Load the base Whisper model
        # Use 8-bit quantization on CUDA if user enabled "Reduce GPU RAM" and bitsandbytes is available
        # Skip on Intel Macs as bitsandbytes is not available there
        reduce_gpu_memory = os.getenv("BUZZ_REDUCE_GPU_MEMORY", "false") != "false"
        use_8bit = False
        if device == "cuda" and reduce_gpu_memory and not is_intel_mac():
            try:
                import bitsandbytes  # noqa: F401
                use_8bit = True
                print("Using 8-bit quantization for reduced GPU memory usage")
            except ImportError:
                print("bitsandbytes not available, using standard precision for PEFT model")

        if use_8bit:
            quantization_config = BitsAndBytesConfig(load_in_8bit=True)
            model = WhisperForConditionalGeneration.from_pretrained(
                base_model_path,
                quantization_config=quantization_config,
                device_map="auto"
            )
        else:
            model = WhisperForConditionalGeneration.from_pretrained(
                base_model_path,
                dtype=torch_dtype,
                low_cpu_mem_usage=True
            )
            model.to(device)

        # Apply the PEFT adapter
        model = PeftModel.from_pretrained(model, peft_model_id)
        model.config.use_cache = True

        # Load feature extractor and tokenizer from base model
        feature_extractor = WhisperFeatureExtractor.from_pretrained(base_model_path)
        tokenizer = WhisperTokenizer.from_pretrained(base_model_path, task="transcribe")

        # Create a simple processor-like object that the pipeline expects
        class PeftProcessor:
            def __init__(self, feature_extractor, tokenizer):
                self.feature_extractor = feature_extractor
                self.tokenizer = tokenizer

        processor = PeftProcessor(feature_extractor, tokenizer)

        return model, processor, use_8bit

    def _get_peft_repo_id(self) -> str:
        """Extract HuggingFace repo ID from local cache path for PEFT models."""
        model_id = self.model_id

        # If it's already a repo ID (contains / but not a file path), return as-is
        if "/" in model_id and not os.path.exists(model_id):
            return model_id

        # Extract repo ID from cache path
        if "models--" in model_id:
            parts = model_id.split("models--")
            if len(parts) > 1:
                repo_part = parts[1].split(os.sep + "snapshots")[0]
                repo_id = repo_part.replace("--", "/", 1)
                return repo_id

        # Fallback: return as-is
        return model_id

    def _get_mms_repo_id(self) -> str:
        """Extract HuggingFace repo ID from local cache path or return as-is if already a repo ID."""
        model_id = self.model_id

        # If it's already a repo ID (contains / but not a file path), return as-is
        if "/" in model_id and not os.path.exists(model_id):
            return model_id

        # Extract repo ID from cache path like:
        # Linux: /home/user/.cache/Buzz/models/models--facebook--mms-1b-all/snapshots/xxx
        # Windows: C:\Users\user\.cache\Buzz\models\models--facebook--mms-1b-all\snapshots\xxx
        if "models--" in model_id:
            # Extract the part after "models--" and before "/snapshots" or "\snapshots"
            parts = model_id.split("models--")
            if len(parts) > 1:
                # Split on os.sep to handle both Windows and Unix paths
                repo_part = parts[1].split(os.sep + "snapshots")[0]
                # Convert facebook--mms-1b-all to facebook/mms-1b-all
                repo_id = repo_part.replace("--", "/", 1)
                return repo_id

        # Fallback: return as-is
        return model_id

    def _transcribe_parakeet(
        self,
        audio: Union[str, np.ndarray],
    ):
        """Transcribe using a Parakeet transducer model (TDT / RNN-T / CTC).

        Parakeet models are transducers, not Whisper-style seq2seq models, so they
        must be loaded with AutoModelForTDT/RNNT/CTC rather than
        AutoModelForSpeechSeq2Seq. The transformers ASR pipeline supports them via
        its "tdt" path, but that path returns text only (requesting timestamps
        raises), so we chunk the audio ourselves to keep per-segment timing for
        longer files and to report progress.
        """
        from transformers import (
            AutoConfig,
            AutoModelForCTC,
            AutoModelForRNNT,
            AutoModelForTDT,
        )

        force_cpu = os.getenv("BUZZ_FORCE_CPU", "false")
        use_cuda = torch.cuda.is_available() and force_cpu == "false"
        device = "cuda" if use_cuda else "cpu"
        torch_dtype = torch.float16 if use_cuda else torch.float32

        # Pick the right auto class for the transducer variant
        model_type = AutoConfig.from_pretrained(self.model_id).model_type
        auto_class = {
            "parakeet_tdt": AutoModelForTDT,
            "parakeet_rnnt": AutoModelForRNNT,
            "parakeet_ctc": AutoModelForCTC,
        }.get(model_type, AutoModelForTDT)

        model = auto_class.from_pretrained(
            self.model_id, dtype=torch_dtype, low_cpu_mem_usage=True
        )
        model.to(device)

        processor = AutoProcessor.from_pretrained(self.model_id)
        sampling_rate = processor.feature_extractor.sampling_rate

        # Load audio into a mono float32 array at the model's sampling rate
        audio_array = load_audio_input(audio, sampling_rate)

        pipe = pipeline(
            task="automatic-speech-recognition",
            pipeline_class=PipelineWithProgress,
            model=model,
            tokenizer=processor.tokenizer,
            feature_extractor=processor.feature_extractor,
            device=device,
            dtype=torch_dtype,
        )

        # The transducer pipeline returns text only (no timestamps), so split the
        # audio into fixed windows and emit one segment per non-empty window.
        chunk_seconds = 30
        chunk_size = int(chunk_seconds * sampling_rate)
        total_samples = len(audio_array)

        segments = []
        texts = []
        for start_idx in range(0, total_samples, chunk_size):
            progress = int((start_idx / total_samples) * 100) if total_samples else 0
            sys.stderr.write(f"{progress}%\n")

            chunk = audio_array[start_idx:start_idx + chunk_size]
            if len(chunk) == 0:
                continue

            text = (pipe(chunk).get("text") or "").strip()
            if not text:
                continue

            start_s = start_idx / sampling_rate
            end_s = min(start_idx + chunk_size, total_samples) / sampling_rate
            segments.append({
                "start": start_s,
                "end": end_s,
                "text": text,
                "translation": "",
            })
            texts.append(text)

        sys.stderr.write("100%\n")

        return {
            "text": " ".join(texts),
            "segments": segments,
        }

    def _transcribe_vibevoice(
        self,
        audio: Union[str, np.ndarray],
        initial_prompt: str = "",
    ):
        """Transcribe using a VibeVoice ASR model (microsoft/VibeVoice-ASR-HF).

        VibeVoice ASR is not a Whisper-style seq2seq model; it is loaded with
        VibeVoiceAsrForConditionalGeneration and driven through the processor's
        chat-template based ``apply_transcription_request`` helper. The model can
        transcribe up to an hour of audio in a single pass and emits timestamped,
        speaker-attributed segments, so we parse those directly instead of chunking
        the audio ourselves.
        """
        from transformers import VibeVoiceAsrForConditionalGeneration

        force_cpu = os.getenv("BUZZ_FORCE_CPU", "false")
        use_cuda = torch.cuda.is_available() and force_cpu == "false"
        device = "cuda" if use_cuda else "cpu"
        torch_dtype = torch.float16 if use_cuda else torch.float32

        model = VibeVoiceAsrForConditionalGeneration.from_pretrained(
            self.model_id, dtype=torch_dtype, low_cpu_mem_usage=True
        )
        model.to(device)

        # The model ships a generation_config that sets both max_new_tokens and
        # max_length to the same value; keeping only max_new_tokens avoids the
        # "both ... seem to have been set" warning without changing behaviour.
        if getattr(model.generation_config, "max_new_tokens", None) is not None:
            model.generation_config.max_length = None

        processor = AutoProcessor.from_pretrained(self.model_id)
        sampling_rate = processor.feature_extractor.sampling_rate

        sys.stderr.write("0%\n")

        # Load audio into a mono float32 array ourselves with ffmpeg. If we hand the
        # processor a file path instead, its chat-template loader routes through
        # transformers' load_audio(), which imports torchcodec and can hard-crash
        # (std::bad_alloc / SIGABRT) on some systems. Passing a numpy array skips
        # that path entirely.
        audio_array = load_audio_input(audio, sampling_rate)

        # An optional prompt provides extra context for proper nouns.
        inputs = processor.apply_transcription_request(
            audio=audio_array, prompt=initial_prompt or None
        )
        inputs = inputs.to(model.device, model.dtype)

        sys.stderr.write("50%\n")

        with torch.no_grad():
            output_ids = model.generate(**inputs)

        # Strip the prompt tokens, keeping only the generated transcription
        generated_ids = output_ids[:, inputs["input_ids"].shape[1]:]

        sys.stderr.write("90%\n")

        # "parsed" returns a list of {Start, End, Speaker, Content} dicts, or the
        # raw string if the model output could not be parsed as JSON.
        parsed = processor.decode(generated_ids[0], return_format="parsed")

        segments = []
        texts = []
        if isinstance(parsed, list):
            for seg in parsed:
                if not isinstance(seg, dict):
                    continue
                text = str(seg.get("Content", "")).strip()
                if not text:
                    continue
                start = float(seg.get("Start") or 0)
                end = float(seg.get("End") or start + 0.1)
                segments.append({
                    "start": start,
                    "end": end,
                    "text": text,
                    "translation": "",
                })
                texts.append(text)
            full_text = " ".join(texts)
        else:
            full_text = str(parsed).strip()

        sys.stderr.write("100%\n")

        return {
            "text": full_text,
            "segments": segments,
        }

    def _transcribe_qwen(
        self,
        audio: Union[str, np.ndarray],
        language: str | None,
    ):
        """Transcribe using a Qwen3 ASR model (e.g. Qwen/Qwen3-ASR-1.7B-hf).

        Qwen3 ASR is a multimodal LLM loaded with AutoModelForMultimodalLM and
        driven through the processor's ``apply_transcription_request`` helper. It
        returns transcription text only (no per-segment timestamps), so we chunk
        the audio into fixed windows ourselves to keep per-segment timing for
        longer files and to report progress.
        """
        from transformers import AutoModelForMultimodalLM

        force_cpu = os.getenv("BUZZ_FORCE_CPU", "false")
        use_cuda = torch.cuda.is_available() and force_cpu == "false"
        device = "cuda" if use_cuda else "cpu"
        torch_dtype = torch.float16 if use_cuda else torch.float32

        model = AutoModelForMultimodalLM.from_pretrained(
            self.model_id, dtype=torch_dtype, low_cpu_mem_usage=True
        )
        model.to(device)

        processor = AutoProcessor.from_pretrained(self.model_id)
        sampling_rate = processor.feature_extractor.sampling_rate

        # Language is a hint in the system prompt; an empty value lets the model
        # auto-detect the spoken language. Qwen3 ASR only supports a fixed set of
        # languages and raises on anything else, so fall back to auto-detection
        # for unsupported codes (e.g. Latvian) instead of crashing.
        language_hint = language or None
        if language_hint is not None:
            try:
                from transformers.models.qwen3_asr.processing_qwen3_asr import (
                    resolve_language,
                )
                resolve_language(language_hint)
            except Exception:
                print(
                    f"Qwen3 ASR does not support language '{language_hint}', "
                    "falling back to automatic language detection"
                )
                language_hint = None

        # Load audio into a mono float32 array with ffmpeg. The processor accepts
        # numpy arrays directly, which also avoids the torchcodec-based load_audio()
        # path that can crash on some systems.
        audio_array = load_audio_input(audio, sampling_rate)

        chunk_seconds = 30
        chunk_size = int(chunk_seconds * sampling_rate)
        total_samples = len(audio_array)

        segments = []
        texts = []
        for start_idx in range(0, total_samples, chunk_size):
            progress = int((start_idx / total_samples) * 100) if total_samples else 0
            sys.stderr.write(f"{progress}%\n")

            chunk = audio_array[start_idx:start_idx + chunk_size]
            if len(chunk) == 0:
                continue

            inputs = processor.apply_transcription_request(
                audio=chunk, language=language_hint
            ).to(model.device, model.dtype)

            with torch.no_grad():
                output_ids = model.generate(**inputs, max_new_tokens=256)

            generated_ids = output_ids[:, inputs["input_ids"].shape[1]:]
            text = (processor.decode(
                generated_ids[0], return_format="transcription_only"
            ) or "").strip()
            if not text:
                continue

            start_s = start_idx / sampling_rate
            end_s = min(start_idx + chunk_size, total_samples) / sampling_rate
            segments.append({
                "start": start_s,
                "end": end_s,
                "text": text,
                "translation": "",
            })
            texts.append(text)

        sys.stderr.write("100%\n")

        return {
            "text": " ".join(texts),
            "segments": segments,
        }

    def _transcribe_fun_asr(
        self,
        audio: Union[str, np.ndarray],
        language: str | None,
        initial_prompt: str = "",
    ):
        """Transcribe using a FunASR model (e.g. FunAudioLLM/Fun-ASR-Nano-2512-hf).

        FunASR Nano is an audio LLM driven through the processor's
        ``apply_transcription_request`` helper. The standard ASR pipeline does not
        work with it, and the transformers export returns text only (no
        timestamps). For files, estimate caption times from the speech inside
        each span. Send the whole span to the model, including quiet edges.
        """
        from transformers.models.fun_asr_nano.processing_fun_asr_nano import (
            LANGUAGE_CODE_TO_NAME,
        )

        force_cpu = os.getenv("BUZZ_FORCE_CPU", "false")
        use_cuda = torch.cuda.is_available() and force_cpu == "false"
        device = "cuda" if use_cuda else "cpu"
        # bfloat16 is the GPU precision validated for this model; float16 is not
        if use_cuda and torch.cuda.is_bf16_supported():
            torch_dtype = torch.bfloat16
        else:
            torch_dtype = torch.float32

        model = AutoModelForSpeechSeq2Seq.from_pretrained(
            self.model_id, dtype=torch_dtype, low_cpu_mem_usage=True
        )
        model.to(device)
        model.eval()

        processor = AutoProcessor.from_pretrained(self.model_id)
        sampling_rate = processor.feature_extractor.sampling_rate

        # Language is a hint in the prompt; an empty value lets the model
        # auto-detect the spoken language. FunASR Nano only supports Chinese,
        # English and Japanese and raises on anything else, so fall back to
        # auto-detection for unsupported codes instead of crashing.
        language_hint = language or None
        if (
            language_hint is not None
            and language_hint.lower() not in LANGUAGE_CODE_TO_NAME
            and language_hint not in LANGUAGE_CODE_TO_NAME.values()
        ):
            print(
                f"FunASR does not support language '{language_hint}', "
                "falling back to automatic language detection"
            )
            language_hint = None

        # Load audio into a mono float32 array with ffmpeg, which also avoids the
        # torchcodec-based load_audio() path that can crash on some systems.
        audio_array = load_audio_input(audio, sampling_rate)

        total_samples = len(audio_array)
        if isinstance(audio, str):
            from buzz.transcriber.openai_transcription import split_at_pauses

            spans = split_at_pauses(audio_array, sampling_rate)
        else:
            # RecordingTranscriber already splits microphone input at pauses.
            size = 30 * sampling_rate
            spans = [
                (start, min(start + size, total_samples), start, min(start + size, total_samples))
                for start in range(0, total_samples, size)
            ]

        segments = []
        texts = []
        for start, end, speech_start, speech_end in spans:
            sys.stderr.write(f"{int(start / total_samples * 100)}%\n")
            chunk = audio_array[start:end]
            if not np.any(chunk):
                continue

            # An optional prompt provides extra context for domain terms.
            inputs = processor.apply_transcription_request(
                audio=chunk,
                language=language_hint,
                prompt=initial_prompt or None,
                processor_kwargs={"audio_kwargs": {"sampling_rate": sampling_rate}},
            ).to(model.device, model.dtype)

            with torch.inference_mode():
                output_ids = model.generate(**inputs, max_new_tokens=256, do_sample=False)

            generated_ids = output_ids[:, inputs["input_ids"].shape[1]:]
            text = (processor.decode(generated_ids[0], skip_special_tokens=True) or "").strip()
            if not text:
                continue

            segments.append({
                "start": speech_start / sampling_rate,
                "end": speech_end / sampling_rate,
                "text": text,
                "translation": "",
            })
            texts.append(text)

        sys.stderr.write("100%\n")

        return {
            "text": " ".join(texts),
            "segments": segments,
        }

    def _transcribe_mms(
        self,
        audio: Union[str, np.ndarray],
        language: str,
    ):
        """Transcribe using MMS (Massively Multilingual Speech) model."""
        from transformers import Wav2Vec2ForCTC, AutoProcessor as MMSAutoProcessor

        force_cpu = os.getenv("BUZZ_FORCE_CPU", "false")
        use_cuda = cuda_works() and force_cpu == "false"
        device = "cuda" if use_cuda else "cpu"

        # Map language code to ISO 639-3 for MMS
        mms_language = map_language_to_mms(language)
        print(f"MMS transcription with language: {mms_language} (original: {language})")

        sys.stderr.write("0%\n")

        # Use repo ID for MMS to allow adapter downloads
        # Local paths don't work for adapter downloads
        repo_id = self._get_mms_repo_id()
        print(f"MMS using repo ID: {repo_id} (from model_id: {self.model_id})")

        # Load processor and model with target language
        # This will download the language adapter if not cached
        processor = MMSAutoProcessor.from_pretrained(
            repo_id,
            target_lang=mms_language
        )

        model = Wav2Vec2ForCTC.from_pretrained(
            repo_id,
            target_lang=mms_language,
            ignore_mismatched_sizes=True
        )
        model.to(device)

        sys.stderr.write("25%\n")

        # Load and process audio
        audio_array = load_audio_input(
            audio, processor.feature_extractor.sampling_rate
        )

        # Ensure audio is the right sample rate
        sampling_rate = processor.feature_extractor.sampling_rate

        sys.stderr.write("50%\n")

        # Process audio in chunks for progress reporting
        inputs = processor(
            audio_array,
            sampling_rate=sampling_rate,
            return_tensors="pt",
            padding=True
        )
        inputs = {k: v.to(device) for k, v in inputs.items()}

        sys.stderr.write("75%\n")

        # Run inference
        with torch.no_grad():
            outputs = model(**inputs).logits

        # Decode
        ids = torch.argmax(outputs, dim=-1)[0]
        transcription = processor.decode(ids)

        sys.stderr.write("100%\n")

        # Calculate approximate duration for segment
        duration = len(audio_array) / sampling_rate if isinstance(audio_array, np.ndarray) else 0

        # Return in same format as Whisper for consistency
        # MMS doesn't provide word-level timestamps, so we return a single segment
        return {
            "text": transcription,
            "segments": [{
                "start": 0,
                "end": duration,
                "text": transcription.strip(),
                "translation": ""
            }] if transcription.strip() else []
        }


# Alias for backward compatibility
TransformersWhisper = TransformersTranscriber

