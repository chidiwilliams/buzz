import json
import shutil
import subprocess
import time
from unittest.mock import patch

import numpy as np
import pytest

from buzz.ffmpeg_video_player import (
    FfmpegFrameReader,
    FfmpegVideoPlayer,
    _find_ffmpeg,
    _find_ffprobe,
    probe_video,
)
from tests.audio import test_audio_path


@pytest.fixture(scope="module")
def test_video_path(tmp_path_factory):
    path = tmp_path_factory.mktemp("video") / "test.mp4"
    subprocess.run(
        [
            _find_ffmpeg(),
            "-f", "lavfi", "-i", "testsrc=duration=1:size=64x48:rate=10",
            "-f", "lavfi", "-i", "sine=frequency=440:duration=1",
            str(path), "-y", "-loglevel", "quiet",
        ],
        check=True,
    )
    return str(path)


class TestFindFfmpeg:
    def test_returns_string(self):
        assert isinstance(_find_ffmpeg(), str)
        assert len(_find_ffmpeg()) > 0

    def test_returns_string_ffprobe(self):
        assert isinstance(_find_ffprobe(), str)
        assert len(_find_ffprobe()) > 0


class TestProbeVideo:
    @pytest.mark.parametrize("flag", ["attached_pic", "timed_thumbnails", "still_image"])
    def test_skips_artwork_before_playable_video(self, flag):
        streams = [
            {"index": 1, "codec_type": "video", "width": 300, "height": 300, "disposition": {flag: 1, "default": 1}},
            {"index": 2, "codec_type": "video", "width": 64, "height": 48},
        ]
        probed = subprocess.CompletedProcess([], 0, stdout=json.dumps({"streams": streams}))

        with patch("buzz.ffmpeg_video_player.subprocess.run", return_value=probed):
            info = probe_video("concert.mp4")

        assert (info["width"], info["height"]) == (64, 48)
        assert info["video_stream_index"] == 2

    def test_audio_only_file(self):
        info = probe_video(test_audio_path)
        assert info["duration_ms"] > 0
        assert info["has_video"] is False
        assert info["width"] == 0
        assert info["height"] == 0

    def test_video_file(self, test_video_path):
        info = probe_video(test_video_path)
        assert info["has_video"] is True
        assert info["width"] == 64
        assert info["height"] == 48
        assert info["fps"] == pytest.approx(10.0, abs=0.1)
        assert info["duration_ms"] > 0

    @pytest.mark.parametrize(
        "metadata, dimensions",
        [
            ({"side_data_list": [{"rotation": 90}]}, (48, 64)),
            ({"side_data_list": [{"rotation": -90}]}, (48, 64)),
            ({"side_data_list": [{"rotation": 180}]}, (64, 48)),
            ({"tags": {"rotate": "270"}}, (48, 64)),
            ({"tags": {"rotate": "N/A"}}, (64, 48)),
        ],
    )
    def test_dimensions_follow_ffmpeg_autorotation(self, metadata, dimensions):
        stream = {"codec_type": "video", "width": 64, "height": 48, **metadata}
        probed = subprocess.CompletedProcess([], 0, stdout=json.dumps({"streams": [stream]}))

        with patch("buzz.ffmpeg_video_player.subprocess.run", return_value=probed):
            info = probe_video("phone.mov")

        assert (info["width"], info["height"]) == dimensions

    @pytest.mark.parametrize(
        "sar, rotation, expected",
        [
            ("16:15", 0, (720, 540)),
            ("16:15", 90, (540, 720)),
            ("8:9", 0, (640, 576)),
            ("0:1", 0, (720, 576)),
            ("1:0", 0, (720, 576)),
            ("N/A", 0, (720, 576)),
        ],
    )
    def test_display_size_uses_sample_aspect_ratio(self, sar, rotation, expected):
        stream = {
            "codec_type": "video", "width": 720, "height": 576,
            "sample_aspect_ratio": sar, "side_data_list": [{"rotation": rotation}],
        }
        probed = subprocess.CompletedProcess([], 0, stdout=json.dumps({"streams": [stream]}))

        with patch("buzz.ffmpeg_video_player.subprocess.run", return_value=probed):
            info = probe_video("anamorphic.mp4")

        assert (info["width"], info["height"]) == expected

    def test_audio_duration(self):
        info = probe_video(test_audio_path)
        assert info["audio_duration_s"] == pytest.approx(info["duration_ms"] / 1000, abs=0.01)

    @pytest.mark.parametrize("bad", ["N/A", "nan", "inf", "-1"])
    def test_invalid_container_duration_uses_selected_video_duration(self, bad):
        data = {
            "format": {"duration": bad},
            "streams": [
                {"codec_type": "video", "duration": "12"},
                {"codec_type": "video", "duration": "2.5", "disposition": {"default": 1}},
            ],
        }
        probed = subprocess.CompletedProcess([], 0, stdout=json.dumps(data))

        with patch("buzz.ffmpeg_video_player.subprocess.run", return_value=probed):
            info = probe_video("concert.mp4")

        assert info["duration_ms"] == 2500
        assert info["video_stream_index"] == 1

    def test_unknown_stream_duration_keeps_video(self):
        data = {"streams": [{"codec_type": "video", "duration": "N/A"}]}
        probed = subprocess.CompletedProcess([], 0, stdout=json.dumps(data))

        with patch("buzz.ffmpeg_video_player.subprocess.run", return_value=probed):
            info = probe_video("concert.mp4")

        assert info["has_video"]
        assert info["duration_ms"] == 0

    def test_malformed_audio_duration_tag_keeps_the_video(self):
        """A DURATION tag ffmpeg's muxers would not write does not fail the probe."""
        streams = {
            "streams": [
                {"codec_type": "video", "width": 64, "height": 48, "r_frame_rate": "10/1"},
                {"codec_type": "audio", "tags": {"DURATION": "N/A"}},
            ],
            "format": {"duration": "5.0"},
        }
        probed = subprocess.CompletedProcess([], 0, stdout=json.dumps(streams))

        with patch("buzz.ffmpeg_video_player.subprocess.run", return_value=probed):
            info = probe_video("video.ogm")

        assert info["has_video"] is True
        assert info["duration_ms"] == 5000
        assert info["audio_duration_s"] == 0


class TestFfmpegVideoPlayer:
    @pytest.mark.parametrize(
        "first, second, expected_size, channel",
        [
            ("0", "0", (64, 48), 0),  # no default: first playable track (red)
            ("0", "default", (96, 64), 2),  # second track is the default (blue)
            ("default", "default", (64, 48), 0),  # first of two defaults
        ],
    )
    def test_reads_the_video_stream_that_was_probed(
        self, tmp_path, first, second, expected_size, channel
    ):
        video = str(tmp_path / "two-tracks.mkv")
        subprocess.run(
            [
                _find_ffmpeg(), "-v", "error",
                "-f", "lavfi", "-i", "sine=duration=1",
                "-f", "lavfi", "-i", "color=red:size=64x48:rate=10:duration=1",
                "-f", "lavfi", "-i", "color=blue:size=96x64:rate=10:duration=1",
                "-map", "0:a", "-map", "1:v", "-map", "2:v",
                "-c:a", "pcm_s16le", "-c:v", "ffv1",
                "-disposition:v:0", first, "-disposition:v:1", second, video,
            ],
            check=True,
        )

        player = FfmpegVideoPlayer(video)
        try:
            assert (player.width, player.height) == expected_size
            player.start(0)
            for _ in range(150):
                frame = player.get_frame_for_position(0)
                if frame is not None:
                    break
                time.sleep(0.1)
            assert frame is not None
            assert frame[0, 0, channel] > 200
        finally:
            player.close()

    def test_audio_only_has_no_video(self):
        player = FfmpegVideoPlayer(test_audio_path)
        assert player.has_video is False
        assert player.duration_ms > 0
        player.close()

    def test_unprobed_file_has_no_audio_duration(self, tmp_path):
        player = FfmpegVideoPlayer(str(tmp_path / "missing.mp4"))
        assert player.audio_duration_s is None
        player.close()

    def test_video_file_properties(self, test_video_path):
        player = FfmpegVideoPlayer(test_video_path)
        assert player.has_video is True
        assert player.width == 64
        assert player.height == 48
        assert player.fps == pytest.approx(10.0, abs=0.1)
        assert player.duration_ms > 0
        player.close()

    def test_video_with_non_ascii_name(self, test_video_path, tmp_path):
        """ffprobe prints the name as UTF-8, whatever the locale encoding is."""
        path = shutil.copy(test_video_path, tmp_path / "会議の録画.mp4")

        # The default on Western Windows, which cannot decode this name's UTF-8
        with patch("locale.getencoding", return_value="cp1252"):
            player = FfmpegVideoPlayer(str(path))

        assert player.has_video is True
        player.close()

    def test_start_creates_reader(self, test_video_path):
        player = FfmpegVideoPlayer(test_video_path)
        player.start(0)
        assert player._reader is not None
        player.close()

    def test_start_audio_only_no_reader(self):
        player = FfmpegVideoPlayer(test_audio_path)
        player.start(0)
        assert player._reader is None
        player.close()

    def test_get_frame_returns_none_without_start(self, test_video_path):
        player = FfmpegVideoPlayer(test_video_path)
        assert player.get_frame_for_position(0) is None
        player.close()

    def test_get_frame_returns_frame(self, test_video_path):
        player = FfmpegVideoPlayer(test_video_path)
        player.start(0)
        frame = None
        # Generous budget: ffmpeg startup + first-frame delivery can be slow on
        # loaded Windows CI runners.
        for _ in range(150):
            frame = player.get_frame_for_position(500)
            if frame is not None:
                break
            time.sleep(0.1)
        assert frame is not None
        assert isinstance(frame, np.ndarray)
        assert frame.shape == (48, 64, 3)
        player.close()

    def test_last_frame_tracks_returned_frame(self, test_video_path):
        player = FfmpegVideoPlayer(test_video_path)
        player.start(0)
        for _ in range(150):
            frame = player.get_frame_for_position(500)
            if frame is not None:
                break
            time.sleep(0.1)
        assert player.last_frame is not None
        player.close()

    def test_seek_restarts_reader(self, test_video_path):
        player = FfmpegVideoPlayer(test_video_path)
        player.start(0)
        old_reader = player._reader
        player.seek(200)
        assert player._reader is not old_reader
        player.close()

    def test_stop_clears_reader(self, test_video_path):
        player = FfmpegVideoPlayer(test_video_path)
        player.start(0)
        player.stop()
        assert player._reader is None

    def test_close_stops_reader(self, test_video_path):
        player = FfmpegVideoPlayer(test_video_path)
        player.start(0)
        player.close()
        assert player._reader is None


class TestFfmpegFrameReader:
    def test_done_false_while_reading(self, test_video_path):
        info = probe_video(test_video_path)
        reader = FfmpegFrameReader(
            test_video_path, info["width"], info["height"], info["fps"], 0
        )
        time.sleep(0.1)
        # May or may not be done, but must not raise
        _ = reader.done
        reader.stop()

    def test_get_frame_returns_ndarray(self, test_video_path):
        info = probe_video(test_video_path)
        reader = FfmpegFrameReader(
            test_video_path, info["width"], info["height"], info["fps"], 0
        )
        frame = None
        for _ in range(150):
            frame = reader.get_frame_for_position(500.0)
            if frame is not None:
                break
            time.sleep(0.1)
        assert frame is not None
        assert frame.shape == (info["height"], info["width"], 3)
        reader.stop()

    def test_get_frame_returns_none_when_empty(self, test_video_path):
        info = probe_video(test_video_path)
        reader = FfmpegFrameReader(
            test_video_path, info["width"], info["height"], info["fps"], 0
        )
        # Ask for a frame before any are buffered (position far in future)
        # Result may be None or a frame — just must not raise
        _ = reader.get_frame_for_position(0.0)
        reader.stop()

    def test_done_true_after_all_frames_consumed(self, test_video_path):
        info = probe_video(test_video_path)
        reader = FfmpegFrameReader(
            test_video_path, info["width"], info["height"], info["fps"], 0
        )
        # Drain all frames
        for _ in range(200):
            time.sleep(0.05)
            reader.get_frame_for_position(float(_ * 50))
            if reader.done:
                break
        assert reader.done
        reader.stop()

    def test_stop_terminates_process(self, test_video_path):
        info = probe_video(test_video_path)
        reader = FfmpegFrameReader(
            test_video_path, info["width"], info["height"], info["fps"], 0
        )
        time.sleep(0.1)
        reader.stop()
        # After stop, thread should finish quickly
        reader._thread.join(timeout=2.0)
        assert not reader._thread.is_alive()
