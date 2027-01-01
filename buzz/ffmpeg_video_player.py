import json
import logging
from dataclasses import dataclass
import subprocess
import threading
import time
from collections import deque
from typing import Optional

import numpy as np

from buzz.ffmpeg_utils import (
    audio_stream_duration,
    find_ffmpeg,
    find_ffprobe,
    parse_duration_seconds,
)
from buzz.pip_utils import subprocess_hide_window_kwargs


_find_ffmpeg = find_ffmpeg
_find_ffprobe = find_ffprobe


def probe_video(file_path: str) -> dict:
    """Returns dict with duration_ms, fps, width, height, has_video, video_stream_index, audio_duration_s."""
    ffprobe = _find_ffprobe()
    result = subprocess.run(
        [ffprobe, "-v", "quiet", "-print_format", "json",
         "-show_streams", "-show_format", file_path],
        capture_output=True, check=True, text=True,
        encoding="utf-8", errors="replace",
        **subprocess_hide_window_kwargs(),
    )
    info = json.loads(result.stdout)

    duration_s = parse_duration_seconds((info.get("format") or {}).get("duration")) or 0
    width = height = 0
    fps = 25.0
    video_stream_index = None

    # Stable ordering keeps the first playable track as the fallback and
    # preserves the original stream index when ffprobe omits it.
    streams = sorted(
        enumerate(info.get("streams", [])),
        key=lambda item: bool((item[1].get("disposition") or {}).get("default")),
        reverse=True,
    )
    for index, stream in streams:
        if stream.get("codec_type") == "video":
            disposition = stream.get("disposition") or {}
            if any(disposition.get(flag) for flag in ("attached_pic", "timed_thumbnails", "still_image")):
                continue
            video_stream_index = int(stream.get("index", index))
            width = int(stream.get("width", 0))
            height = int(stream.get("height", 0))
            # Raw RGB frames carry no pixel aspect ratio. Fit the square-pixel
            # preview inside the coded dimensions before applying rotation.
            sar = stream.get("sample_aspect_ratio")
            if isinstance(sar, str) and width > 0 and height > 0:
                try:
                    num, den = map(int, sar.split(":"))
                    if 0 < num < den:
                        width = max(1, round(width * num / den))
                    elif 0 < den < num:
                        height = max(1, round(height * den / num))
                except ValueError:
                    pass
            # FFmpeg rotates frames before applying the reader's output size.
            # Use display dimensions so portrait recordings are not stretched.
            rotation = next(
                (data["rotation"] for data in stream.get("side_data_list", []) if "rotation" in data),
                stream.get("tags", {}).get("rotate", 0),
            )
            try:
                if float(rotation) % 180 == 90:
                    width, height = height, width
            except (TypeError, ValueError):
                pass
            rfr = stream.get("r_frame_rate", "25/1")
            try:
                n, d = rfr.split("/")
                fps = float(n) / float(d)
            except Exception:
                fps = 25.0
            if not duration_s:
                duration_s = parse_duration_seconds(stream.get("duration")) or 0
            break

    return {
        "duration_ms": int(duration_s * 1000),
        "fps": fps,
        "width": width,
        "height": height,
        "has_video": video_stream_index is not None,
        "video_stream_index": video_stream_index,
        # For sizing the decoded audio, so its decoder need not probe again
        "audio_duration_s": audio_stream_duration(info),
    }


@dataclass
class _VideoParams:
    file_path: str
    width: int
    height: int
    fps: float
    frame_size: int
    start_ms: float
    stream_index: Optional[int]


class FfmpegFrameReader:
    """
    Reads raw RGB24 video frames from a file via ffmpeg in a background thread.
    Frames are buffered as (timestamp_ms, ndarray) pairs.
    """

    MAX_BUFFER = 60

    def __init__(self, file_path: str, width: int, height: int, fps: float,
                 start_ms: int = 0, *, stream_index: Optional[int] = None):
        self._params = _VideoParams(
            file_path=file_path,
            width=width,
            height=height,
            fps=fps,
            frame_size=width * height * 3,
            start_ms=float(start_ms),
            stream_index=stream_index,
        )

        self._lock = threading.Lock()
        self._frames: deque = deque()
        self._done = False
        self._stop_event = threading.Event()
        self._proc: Optional[subprocess.Popen] = None

        self._thread = threading.Thread(target=self._read_loop, daemon=True)
        self._thread.start()

    @property
    def done(self) -> bool:
        with self._lock:
            return self._done and len(self._frames) == 0

    def _read_loop(self):
        ffmpeg = _find_ffmpeg()
        cmd = [
            ffmpeg,
            "-ss", str(self._params.start_ms / 1000.0),
            "-i", self._params.file_path,
        ]
        # Without a mapping, FFmpeg may pick a larger track than the one probed.
        if self._params.stream_index is not None:
            cmd.extend(["-map", f"0:{self._params.stream_index}"])
        cmd += [
            "-f", "rawvideo",
            "-pix_fmt", "rgb24",
            "-s", f"{self._params.width}x{self._params.height}",
            "-r", str(self._params.fps),
            "-an",
            "-",
        ]
        try:
            self._proc = subprocess.Popen(
                cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                **subprocess_hide_window_kwargs(),
            )
            frame_ms = 1000.0 / self._params.fps
            pos = self._params.start_ms

            while not self._stop_event.is_set():
                # Throttle when buffer is full
                while not self._stop_event.is_set():
                    with self._lock:
                        if len(self._frames) < self.MAX_BUFFER:
                            break
                    time.sleep(0.005)

                if self._stop_event.is_set():
                    break

                raw = self._proc.stdout.read(self._params.frame_size)
                if len(raw) < self._params.frame_size:
                    with self._lock:
                        self._done = True
                    break

                arr = np.frombuffer(raw, dtype=np.uint8).reshape(
                    (self._params.height, self._params.width, 3)
                ).copy()
                with self._lock:
                    self._frames.append((pos, arr))
                pos += frame_ms

        except Exception:
            logging.debug("FfmpegFrameReader: read loop error", exc_info=True)
            with self._lock:
                self._done = True
        finally:
            if self._proc:
                try:
                    self._proc.stdout.close()
                    self._proc.kill()
                    self._proc.wait()
                except Exception:
                    pass

    def get_frame_for_position(self, position_ms: float) -> Optional[np.ndarray]:
        """Return best frame for position_ms, draining stale frames."""
        with self._lock:
            if not self._frames:
                return None

            frame_ms = 1000.0 / self._params.fps
            # Drain frames that are more than one frame period behind
            while len(self._frames) > 1:
                ts, _ = self._frames[0]
                if ts < position_ms - frame_ms:
                    self._frames.popleft()
                else:
                    break

            if not self._frames:
                return None

            ts, frame = self._frames[0]
            if ts <= position_ms + frame_ms:
                self._frames.popleft()
                return frame

            return None

    def stop(self):
        self._stop_event.set()
        if self._proc:
            try:
                self._proc.kill()
            except Exception:
                pass


@dataclass
class _VideoInfo:
    duration_ms: int
    fps: float
    width: int
    height: int
    has_video: bool
    # None if the file could not be probed
    audio_duration_s: Optional[float] = None
    video_stream_index: Optional[int] = None


class FfmpegVideoPlayer:
    """
    Provides software-decoded RGB video frames via ffmpeg.
    Avoids Qt's GPU video renderer which can produce green stripe artefacts.
    Call get_frame_for_position(position_ms) from a display timer.
    """

    def __init__(self, file_path: str):
        self._file_path = file_path
        self._reader: Optional[FfmpegFrameReader] = None
        self._last_frame: Optional[np.ndarray] = None

        try:
            info = probe_video(file_path)
            self._info = _VideoInfo(
                duration_ms=info["duration_ms"],
                fps=max(info["fps"], 1.0),
                width=info["width"],
                height=info["height"],
                has_video=info["has_video"] and info["width"] > 0 and info["height"] > 0,
                audio_duration_s=info["audio_duration_s"],
                video_stream_index=info["video_stream_index"],
            )
        except Exception:
            logging.warning("FfmpegVideoPlayer: probe failed for %s", file_path, exc_info=True)
            self._info = _VideoInfo(duration_ms=0, fps=25.0, width=0, height=0, has_video=False)

    @property
    def duration_ms(self) -> int:
        return self._info.duration_ms

    @property
    def fps(self) -> float:
        return self._info.fps

    @property
    def width(self) -> int:
        return self._info.width

    @property
    def height(self) -> int:
        return self._info.height

    @property
    def has_video(self) -> bool:
        return self._info.has_video

    @property
    def audio_duration_s(self) -> Optional[float]:
        """Duration of the audio stream, 0 if unknown, or None if the probe failed."""
        return self._info.audio_duration_s

    def start(self, position_ms: int = 0):
        if self._reader:
            self._reader.stop()
        if self._info.has_video:
            self._reader = FfmpegFrameReader(
                self._file_path, self._info.width, self._info.height, self._info.fps, position_ms,
                stream_index=self._info.video_stream_index,
            )

    def seek(self, position_ms: int):
        self.start(position_ms)

    def get_frame_for_position(self, position_ms: int) -> Optional[np.ndarray]:
        if self._reader is None:
            return None
        frame = self._reader.get_frame_for_position(float(position_ms))
        if frame is not None:
            self._last_frame = frame
        return frame

    @property
    def last_frame(self) -> Optional[np.ndarray]:
        return self._last_frame

    def stop(self):
        if self._reader:
            self._reader.stop()
            self._reader = None

    def close(self):
        self.stop()
