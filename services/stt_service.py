"""Local speech-to-text service powered by Faster-Whisper."""

from __future__ import annotations

import logging
import threading
from dataclasses import dataclass
from typing import Any, Optional

import numpy as np

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class TranscriptionResult:
    """Result of local Faster-Whisper transcription."""

    text: str
    language: Optional[str] = None
    duration_seconds: float = 0.0


class STTService:
    """Independent local Faster-Whisper STT wrapper (small / CPU / INT8)."""

    def __init__(
        self,
        model_size: str = "small",
        device: str = "cpu",
        compute_type: str = "int8",
        language: Optional[str] = "en",
        sample_rate: int = 16000,
        silence_rms_threshold: float = 1e-4,
        *,
        model: Optional[Any] = None,
    ) -> None:
        self.model_size = model_size
        self.device = device
        self.compute_type = compute_type
        self.language = language or None
        self.sample_rate = int(sample_rate)
        self.silence_rms_threshold = float(silence_rms_threshold)
        self._model = model
        self._model_lock = threading.Lock()

    @property
    def is_loaded(self) -> bool:
        return self._model is not None

    def load_model(self) -> Any:
        """Load the local Faster-Whisper model if not already loaded."""
        with self._model_lock:
            if self._model is not None:
                return self._model
            from faster_whisper import WhisperModel

            logger.info(
                "Loading Faster-Whisper model='%s' device='%s' compute_type='%s'",
                self.model_size,
                self.device,
                self.compute_type,
            )
            self._model = WhisperModel(
                self.model_size,
                device=self.device,
                compute_type=self.compute_type,
            )
            return self._model

    def transcribe(self, audio: np.ndarray) -> TranscriptionResult:
        """Transcribe a 1D float32 numpy array sampled at 16 kHz."""
        samples = np.asarray(audio, dtype=np.float32)
        if samples.ndim > 1:
            samples = np.mean(samples, axis=1)
        samples = np.squeeze(samples)

        if samples.size == 0:
            return TranscriptionResult(text="", language=self.language, duration_seconds=0.0)

        duration = float(samples.size) / float(self.sample_rate)
        max_abs = float(np.max(np.abs(samples)))
        if max_abs > 1.0:
            samples = samples / max_abs

        rms = float(np.sqrt(np.mean(np.square(samples))))
        if rms < self.silence_rms_threshold:
            return TranscriptionResult(text="", language=self.language, duration_seconds=duration)

        model = self.load_model()
        segments, info = model.transcribe(
            samples,
            language=self.language,
            beam_size=5,
        )
        parts = [seg.text.strip() for seg in segments if getattr(seg, "text", "").strip()]
        text = " ".join(parts).strip()
        detected_lang = getattr(info, "language", self.language)
        return TranscriptionResult(
            text=text,
            language=detected_lang,
            duration_seconds=duration,
        )
