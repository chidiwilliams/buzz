"""Bounded WAV upload and response conversion for Kapture 3.1."""

import io
import logging
import time
import wave

import av
import numpy as np
import requests

API_URL = "https://api.fonada.ai/v3/asr/transcribe"
SAMPLE_RATE = 16_000
# The v3 endpoint's observed implementations split by duration as well as size.
TARGET_UPLOAD_BYTES = 20 * 1024 * 1024
WAV_HEADER_BYTES = 44
MAX_UPLOAD_BYTES = 25 * 1024 * 1024
MAX_SAMPLES = min(60 * SAMPLE_RATE, (TARGET_UPLOAD_BYTES - WAV_HEADER_BYTES) // 2)
# Fonada's free tier allows 10 requests/minute. A little over six seconds
# between starts avoids bursts while matching the established client behavior.
MIN_REQUEST_INTERVAL = 6.2
LANGUAGES = {"auto", "bn", "en", "gu", "hi", "kn", "ml", "mr", "or", "pa", "ta", "te"}
CODEMIX_LANGUAGES = {"auto", "hi", "ta", "te"}


def validate_options(language, options):
    if language not in LANGUAGES:
        raise ValueError(f"Kapture 3.1 does not support language {language!r}.")
    mode = options.get("mode", "native")
    if mode not in {"native", "codemix"}:
        raise ValueError(f"Invalid FonadaLabs mode: {mode!r}.")
    if mode == "codemix" and language not in CODEMIX_LANGUAGES:
        raise ValueError("Code-mix supports auto, Hindi, Tamil and Telugu only.")
    fallback = str(options.get("fallback_language") or "").strip().lower()
    if fallback and language != "auto":
        raise ValueError("Fallback language requires automatic language detection.")
    if fallback and fallback not in LANGUAGES - {"auto"}:
        raise ValueError(f"Invalid fallback language: {fallback!r}.")
    boost = int(options.get("hotword_boost", 3))
    if not 0 <= boost <= 20:
        raise ValueError("Hot word boost must be between 0 and 20.")
    hotwords = [
        word.strip()
        for word in str(options.get("hotwords") or "").split(",")
        if word.strip()
    ]
    if len(hotwords) > 500:
        raise ValueError("Kapture accepts at most 500 hot words.")
    return mode, hotwords, boost, fallback


def wav_bytes(samples):
    pcm = (np.clip(samples, -1, 1) * 32767).astype("<i2")
    output = io.BytesIO()
    with wave.open(output, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(SAMPLE_RATE)
        wav.writeframes(pcm.tobytes())
    return output.getvalue()


def transcribe_samples(
    samples, api_key, language, options, is_canceled=lambda: False, request_state=None
):
    mode, hotwords, boost, fallback = validate_options(language, options)
    if mode != "native" or hotwords or fallback:
        raise ValueError("The FonadaLabs v3 ASR endpoint does not support mode, hotwords, or fallback language.")
    audio = wav_bytes(samples)
    if len(audio) > MAX_UPLOAD_BYTES:
        raise ValueError("FonadaLabs audio upload exceeds 25 MiB.")
    data = {"language_id": language}
    server_failures = 0
    rate_failures = 0
    while True:
        if is_canceled():
            raise RuntimeError("Transcription canceled")
        if request_state is not None:
            delay = max(0.0, request_state["next_at"] - time.monotonic())
            while delay > 0:
                if is_canceled():
                    raise RuntimeError("Transcription canceled")
                time.sleep(min(1.0, delay))
                delay = request_state["next_at"] - time.monotonic()
        try:
            response = requests.post(
                API_URL,
                headers={"Authorization": f"Bearer {api_key}"},
                files={"file": ("audio.wav", audio, "audio/wav")},
                data=data,
                timeout=(60, 600),
            )
        except (requests.exceptions.ConnectionError, requests.exceptions.Timeout) as error:
            if server_failures >= 2:
                raise RuntimeError(f"FonadaLabs connection failed: {error}") from error
            server_failures += 1
            delay = 2 ** server_failures
            logging.info("FonadaLabs connection stalled; retrying in %ss", delay)
            time.sleep(delay)
            continue
        if request_state is not None:
            request_state["next_at"] = time.monotonic() + MIN_REQUEST_INTERVAL
        if response.status_code == 429:
            try:
                detail = response.json().get("detail", {})
            except (ValueError, AttributeError):
                detail = {}
            if isinstance(detail, dict) and detail.get("error") in {
                "rate_limit_exceeded", "concurrent_limit_exceeded"
            } and rate_failures < 10:
                rate_failures += 1
                try:
                    delay = float(detail.get("details", {}).get("retry_after_seconds", 60))
                except (TypeError, ValueError, AttributeError):
                    delay = 60
                delay = max(1, min(300, delay)) + 1
                logging.info("FonadaLabs rate limit: waiting %.0fs before retrying this chunk", delay)
                while delay > 0:
                    if is_canceled():
                        raise RuntimeError("Transcription canceled")
                    step = min(1, delay)
                    time.sleep(step)
                    delay -= step
                continue
        if response.status_code in {502, 503, 504} and server_failures < 2:
            server_failures += 1
            time.sleep(2 ** server_failures)
            continue
        break
    if not response.ok:
        try:
            detail = response.json().get("detail", {})
        except (ValueError, AttributeError):
            detail = {}
        message = detail.get("message") if isinstance(detail, dict) else str(detail)
        raise RuntimeError(
            f"FonadaLabs HTTP {response.status_code}: {message or response.reason}"
        )
    result = response.json()
    if not isinstance(result.get("text"), str):
        raise RuntimeError("FonadaLabs response has no transcript text.")
    return result


def _decoded_chunks(path):
    """Yield bounded 16 kHz mono float32 blocks without loading the file at once."""
    with av.open(path) as media:
        if not media.streams.audio:
            raise ValueError("The selected file contains no audio stream.")
        resampler = av.AudioResampler(format="flt", layout="mono", rate=SAMPLE_RATE)
        pending = []
        pending_size = 0
        for frame in media.decode(media.streams.audio[0]):
            for converted in resampler.resample(frame):
                part = converted.to_ndarray().reshape(-1)
                pending.append(part)
                pending_size += part.size
                if pending_size >= MAX_SAMPLES:
                    block = np.concatenate(pending)
                    while block.size >= MAX_SAMPLES:
                        yield block[:MAX_SAMPLES]
                        block = block[MAX_SAMPLES:]
                    pending = [block] if block.size else []
                    pending_size = block.size
        for converted in resampler.resample(None):
            part = converted.to_ndarray().reshape(-1)
            pending.append(part)
            pending_size += part.size
        if pending_size:
            block = np.concatenate(pending)
            while block.size >= MAX_SAMPLES:
                yield block[:MAX_SAMPLES]
                block = block[MAX_SAMPLES:]
            if block.size:
                yield block


def _estimated_samples(path):
    """Use container duration for progress; decoding remains the source of truth."""
    with av.open(path) as media:
        if not media.streams.audio:
            return None
        stream = media.streams.audio[0]
        if stream.duration is not None and stream.time_base is not None:
            return max(1, round(float(stream.duration * stream.time_base) * SAMPLE_RATE))
        if media.duration is not None:
            return max(1, round(media.duration * SAMPLE_RATE / av.time_base))
    return None


def transcribe_file(request, api_key, language, options):
    from buzz import metadata_cache
    from buzz.transcriber.transcriber import Segment

    segments = []
    responses = []
    offset_samples = 0
    estimated_samples = _estimated_samples(request.file_path)
    request_state = {"next_at": 0.0}
    request.progress(0.0)
    for chunk in _decoded_chunks(request.file_path):
        if request.is_canceled():
            return []
        response = transcribe_samples(
            chunk, api_key, language, options, request.is_canceled, request_state
        )
        if request.is_canceled():
            return []
        offset_ms = round(offset_samples * 1000 / SAMPLE_RATE)
        responses.append({"offset_ms": offset_ms, "response": response})
        for start, end, text in response_segments(response, offset_ms, chunk.size):
            segments.append(Segment(start=start, end=end, text=text))
        offset_samples += chunk.size
        if estimated_samples:
            request.progress(min(0.99, offset_samples / estimated_samples))
    if request.transcription_id is not None and not request.is_canceled():
        metadata_cache.save_metadata(
            request.transcription_id,
            metadata_cache.FONADALABS,
            {"model": "kapture_v3_1", "responses": responses},
        )
    request.progress(1.0)
    return segments


def response_segments(response, offset_ms, sample_count):
    """Convert Kapture's relative chunk times to absolute Buzz milliseconds."""
    chunks = response.get("transcript_chunks") or []
    if chunks:
        return [
            (
                offset_ms + round(float(item["start_s"]) * 1000),
                offset_ms + round(float(item["end_s"]) * 1000),
                str(item["text"]).strip(),
            )
            for item in chunks
            if str(item.get("text") or "").strip()
        ]
    text = response["text"].strip()
    if text:
        return [(offset_ms, offset_ms + round(sample_count * 1000 / SAMPLE_RATE), text)]
    return []
