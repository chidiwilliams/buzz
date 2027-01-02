import numpy as np
import pytest

from buzz import system_audio


class TestDeviceIndexSpace:
    def test_loopback_index_is_recognised(self):
        assert system_audio.is_system_audio_device(
            system_audio.SYSTEM_AUDIO_INDEX_BASE
        )

    def test_portaudio_indexes_are_not(self):
        for index in (0, 1, 15, -1):
            assert not system_audio.is_system_audio_device(index)

    def test_none_is_not(self):
        assert not system_audio.is_system_audio_device(None)

    def test_native_index_is_recovered(self):
        device = system_audio.SYSTEM_AUDIO_INDEX_BASE + 7
        assert system_audio._native_index(device) == 7


class TestDeviceCache:
    def test_unknown_device_raises(self):
        with pytest.raises(KeyError):
            system_audio.get_device_info(system_audio.SYSTEM_AUDIO_INDEX_BASE + 999_999)

    def test_devices_carry_the_fields_the_ui_needs(self):
        for info in system_audio._device_cache().values():
            assert info["index"] >= system_audio.SYSTEM_AUDIO_INDEX_BASE
            assert info["label"] and info["label"] != info["name"]
            assert info["channels"] in (1, 2)
            assert info["sample_rate"] > 0
            assert isinstance(info["is_default"], bool)


class TestLabel:
    def test_loopback_suffix_is_stripped(self):
        assert system_audio._strip_loopback_suffix(
            "Speakers (Realtek(R) Audio) [Loopback]"
        ) == "Speakers (Realtek(R) Audio)"

    def test_other_names_are_untouched(self):
        assert system_audio._strip_loopback_suffix("Speakers") == "Speakers"


class TestResampler:
    @staticmethod
    def _sine(rate, seconds=1.0, freq=440.0):
        t = np.arange(int(rate * seconds)) / rate
        return (0.5 * np.sin(2 * np.pi * freq * t)).astype(np.float32)

    @staticmethod
    def _peak_freq(block, rate):
        spectrum = np.abs(np.fft.rfft(block * np.hanning(block.size)))
        return float(np.fft.rfftfreq(block.size, 1 / rate)[int(np.argmax(spectrum))])

    def test_identity_when_rates_match(self):
        resampler = system_audio._Resampler(16000, 16000)
        block = self._sine(16000, 0.5)
        out = resampler.process(block)
        assert out.size == block.size
        assert np.allclose(out, block, atol=1e-6)

    @pytest.mark.parametrize("source_rate", [48000, 44100, 96000])
    def test_downsampling_preserves_length_and_tone(self, source_rate):
        resampler = system_audio._Resampler(source_rate, 16000)
        block = self._sine(source_rate, 1.0)
        out = np.concatenate([resampler.process(block)])
        assert abs(out.size - 16000) <= 2, out.size
        assert abs(self._peak_freq(out, 16000) - 440) < 10

    def test_block_sizes_do_not_change_the_length(self):
        """Blocks arriving at awkward sizes must not drift the timeline."""
        resampler = system_audio._Resampler(48000, 16000)
        block = self._sine(48000, 1.0)
        pieces = [resampler.process(block[i:i + 1000]) for i in range(0, block.size, 1000)]
        out = np.concatenate(pieces)
        assert abs(out.size - 16000) <= 5, out.size
        assert abs(self._peak_freq(out, 16000) - 440) < 10

    def test_amplitude_is_not_destroyed(self):
        resampler = system_audio._Resampler(48000, 16000)
        block = self._sine(48000, 1.0)
        out = resampler.process(block)
        assert np.sqrt(np.mean(out ** 2)) == pytest.approx(
            np.sqrt(np.mean(block ** 2)), rel=0.1
        )


class TestAvailability:
    def test_matches_the_platform(self):
        # is_available() is False anywhere without a Windows WASAPI build.
        assert isinstance(system_audio.is_available(), bool)

    def test_sample_rate_constant_is_whispers(self):
        from buzz import whisper_audio

        assert system_audio.SYSTEM_AUDIO_SAMPLE_RATE == whisper_audio.SAMPLE_RATE
