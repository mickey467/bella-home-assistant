"""Unit tests for STTService and TTSService without requiring audio hardware."""

import io
import wave
from types import SimpleNamespace

import numpy as np

from services.stt_service import STTService
from services.tts_service import TTSService


class _FakeWhisperModel:
    def transcribe(self, audio, language=None, beam_size=5):
        assert audio.dtype == np.float32
        assert audio.ndim == 1
        segs = [SimpleNamespace(text=" Turn on the lamp. ")]
        info = SimpleNamespace(language="en")
        return segs, info


class _FakePiperVoice:
    def synthesize_wav(self, text: str, wav_file: wave.Wave_write) -> None:
        wav_file.setnchannels(1)
        wav_file.setsampwidth(2)
        wav_file.setframerate(22050)
        samples = (np.sin(np.linspace(0, 10, 2205)) * 10000).astype(np.int16)
        wav_file.writeframes(samples.tobytes())


class _FakeAudioService:
    def __init__(self) -> None:
        self.played = []
        self.stopped = 0

    def stop_playback(self) -> None:
        self.stopped += 1

    def play_pcm(self, samples: np.ndarray, sample_rate: int, *, interrupt_previous: bool = True):
        self.played.append((samples, sample_rate, interrupt_previous))


def test_stt_silence_and_transcription():
    stt = STTService(model=_FakeWhisperModel())
    silence = np.zeros(16000, dtype=np.float32)
    assert stt.transcribe(silence).text == ""

    tone = np.ones(16000, dtype=np.float32) * 0.2
    res = stt.transcribe(tone)
    assert res.text == "Turn on the lamp."
    assert res.language == "en"


def test_tts_in_memory_without_temp_files(tmp_path):
    fake_audio = _FakeAudioService()
    tts = TTSService(
        voice_path=tmp_path / "dummy.onnx",
        config_path=tmp_path / "dummy.onnx.json",
        audio_service=fake_audio,  # type: ignore[arg-type]
        voice=_FakePiperVoice(),
    )
    ok, err = tts.speak("Hello from Bella.")
    assert ok is True
    assert err is None
    assert len(fake_audio.played) == 1
    pcm, sr, _ = fake_audio.played[0]
    assert sr == 22050
    assert pcm.dtype == np.float32
    assert list(tmp_path.iterdir()) == []
