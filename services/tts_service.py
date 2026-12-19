"""Local text-to-speech service powered by Piper TTS (no temp WAV files)."""

from __future__ import annotations

import io
import json
import logging
import threading
import wave
from pathlib import Path
from typing import Any, Optional

import numpy as np

from services.audio_service import AudioService

logger = logging.getLogger(__name__)


def _import_piper_voice() -> Any:
    try:
        from piper import PiperVoice  # type: ignore[import-not-found]

        return PiperVoice
    except ImportError:
        from piper_tts import PiperVoice  # type: ignore[import-not-found]

        return PiperVoice


class TTSService:
    """Independent local Piper TTS engine playing directly through AudioService."""

    def __init__(
        self,
        voice_path: Path | str,
        config_path: Optional[Path | str] = None,
        audio_service: Optional[AudioService] = None,
        *,
        voice: Optional[Any] = None,
    ) -> None:
        self.voice_path = Path(voice_path)
        self.config_path = (
            Path(config_path) if config_path is not None else Path(f"{self.voice_path}.json")
        )
        self.audio_service = audio_service or AudioService()
        self._voice = voice
        self._voice_lock = threading.Lock()
        self._speak_lock = threading.Lock()
        self._default_sample_rate = 22050

    @property
    def is_loaded(self) -> bool:
        return self._voice is not None

    def load_voice(self) -> Any:
        """Load PiperVoice from the configured local ONNX and JSON files."""
        with self._voice_lock:
            if self._voice is not None:
                return self._voice
            if not self.voice_path.exists():
                raise FileNotFoundError(
                    f"Piper voice ONNX model not found: {self.voice_path}"
                )
            if not self.config_path.exists():
                raise FileNotFoundError(
                    f"Piper voice config JSON not found: {self.config_path}"
                )

            try:
                cfg = json.loads(self.config_path.read_text(encoding="utf-8"))
                self._default_sample_rate = int(
                    cfg.get("audio", {}).get("sample_rate", 22050)
                )
            except Exception:
                self._default_sample_rate = 22050

            PiperVoice = _import_piper_voice()
            logger.info("Loading Piper voice model from %s", self.voice_path)
            self._voice = PiperVoice.load(
                str(self.voice_path),
                config_path=str(self.config_path),
            )
            return self._voice

    def synthesize_to_pcm(self, text: str) -> tuple[np.ndarray, int]:
        """Synthesize speech strictly in memory and return (float32 PCM, sample_rate)."""
        cleaned = text.strip()
        if not cleaned:
            return np.zeros(0, dtype=np.float32), self._default_sample_rate

        voice = self.load_voice()

        # Primary path: Piper's synthesize_wav into an in-memory BytesIO buffer.
        if hasattr(voice, "synthesize_wav"):
            wav_buffer = io.BytesIO()
            with wave.open(wav_buffer, "wb") as wav_out:
                voice.synthesize_wav(cleaned, wav_out)
            wav_buffer.seek(0)
            with wave.open(wav_buffer, "rb") as wav_in:
                sample_rate = wav_in.getframerate()
                channels = wav_in.getnchannels()
                raw_frames = wav_in.readframes(wav_in.getnframes())
            pcm_int16 = np.frombuffer(raw_frames, dtype=np.int16)
            if channels > 1:
                pcm_int16 = pcm_int16.reshape(-1, channels)
            return pcm_int16.astype(np.float32) / 32768.0, sample_rate

        # Fallback path 1: modern piper1-gpl synthesize() yielding AudioChunk objects.
        if hasattr(voice, "synthesize"):
            chunks: list[np.ndarray] = []
            sr = self._default_sample_rate
            for chunk in voice.synthesize(cleaned):
                if hasattr(chunk, "audio_float_array"):
                    chunks.append(np.asarray(chunk.audio_float_array, dtype=np.float32))
                elif hasattr(chunk, "audio_int16_bytes"):
                    pcm = np.frombuffer(chunk.audio_int16_bytes, dtype=np.int16)
                    chunks.append(pcm.astype(np.float32) / 32768.0)
                if hasattr(chunk, "sample_rate"):
                    sr = int(chunk.sample_rate)
            if chunks:
                return np.concatenate(chunks), sr

        # Fallback path 2: legacy synthesize_stream_raw() yielding int16 PCM bytes.
        if hasattr(voice, "synthesize_stream_raw"):
            raw_parts = [bytes(part) for part in voice.synthesize_stream_raw(cleaned)]
            raw_bytes = b"".join(raw_parts)
            pcm_int16 = np.frombuffer(raw_bytes, dtype=np.int16)
            return pcm_int16.astype(np.float32) / 32768.0, self._default_sample_rate

        raise RuntimeError("Loaded PiperVoice does not expose a supported synthesis method.")

    def speak(self, text: str, *, interrupt_previous: bool = True) -> tuple[bool, Optional[str]]:
        """Synthesize and play speech without overlapping or leaving temp WAV files."""
        cleaned = text.strip()
        if not cleaned:
            return True, None

        if interrupt_previous:
            self.audio_service.stop_playback()

        with self._speak_lock:
            try:
                pcm, sample_rate = self.synthesize_to_pcm(cleaned)
                if pcm.size == 0:
                    return True, None
                self.audio_service.play_pcm(
                    pcm,
                    sample_rate,
                    interrupt_previous=interrupt_previous,
                )
                return True, None
            except Exception as exc:
                logger.warning("Piper TTS failed: %s", exc)
                return False, str(exc)

    def stop(self) -> None:
        """Stop active speech playback."""
        self.audio_service.stop_playback()
