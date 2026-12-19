"""Microphone recording and speaker playback service using sounddevice."""

from __future__ import annotations

import logging
import threading
import time
from typing import Optional

import numpy as np

try:
    import sounddevice as sd
except ImportError:  # pragma: no cover - guarded for headless environments
    sd = None  # type: ignore[assignment]

logger = logging.getLogger(__name__)


class AudioService:
    """Manages mono 16 kHz recording and serialized non-overlapping speaker playback."""

    def __init__(
        self,
        sample_rate: int = 16000,
        max_recording_seconds: float = 15.0,
    ) -> None:
        self.sample_rate = int(sample_rate)
        self.max_recording_seconds = max(1.0, float(max_recording_seconds))

        self._rec_lock = threading.Lock()
        self._rec_stream: Optional[object] = None
        self._rec_chunks: list[np.ndarray] = []
        self._recording = False
        self._rec_started_at = 0.0

        self._playback_lock = threading.Lock()
        self._stop_playback = threading.Event()
        self._playing = False

    @property
    def is_recording(self) -> bool:
        with self._rec_lock:
            return self._recording

    @property
    def is_playing(self) -> bool:
        return self._playing

    def record_seconds(self, duration_seconds: float) -> np.ndarray:
        """Record mono float32 audio at configured sample_rate for a fixed duration."""
        if sd is None:
            raise RuntimeError("sounddevice is not installed.")
        duration = max(0.2, min(float(duration_seconds), self.max_recording_seconds))
        frames = int(round(duration * self.sample_rate))
        with self._rec_lock:
            if self._recording:
                raise RuntimeError("A recording is already in progress.")
            self._recording = True
        try:
            audio = sd.rec(
                frames,
                samplerate=self.sample_rate,
                channels=1,
                dtype="float32",
            )
            sd.wait()
            return np.squeeze(np.asarray(audio, dtype=np.float32))
        finally:
            with self._rec_lock:
                self._recording = False

    def start_recording(self) -> None:
        """Start streaming microphone capture until stop_recording() is called."""
        if sd is None:
            raise RuntimeError("sounddevice is not installed.")
        with self._rec_lock:
            if self._recording:
                raise RuntimeError("Recording is already active.")
            self._rec_chunks = []
            self._rec_started_at = time.monotonic()

            def _callback(indata: np.ndarray, frames: int, time_info: object, status: object) -> None:
                if status:
                    logger.debug("Audio input status: %s", status)
                with self._rec_lock:
                    if not self._recording:
                        return
                    if (time.monotonic() - self._rec_started_at) <= self.max_recording_seconds:
                        self._rec_chunks.append(indata.copy())

            stream = sd.InputStream(
                samplerate=self.sample_rate,
                channels=1,
                dtype="float32",
                callback=_callback,
            )
            stream.start()
            self._rec_stream = stream
            self._recording = True

    def stop_recording(self) -> np.ndarray:
        """Stop streaming capture and return 1D float32 audio at self.sample_rate."""
        with self._rec_lock:
            self._recording = False
            stream = self._rec_stream
            self._rec_stream = None
            chunks = list(self._rec_chunks)
            self._rec_chunks = []

        if stream is not None:
            try:
                stream.stop()  # type: ignore[attr-defined]
                stream.close()  # type: ignore[attr-defined]
            except Exception as exc:
                logger.debug("Error closing audio input stream: %s", exc)

        if not chunks:
            return np.zeros(0, dtype=np.float32)
        combined = np.concatenate(chunks, axis=0)
        return np.squeeze(np.asarray(combined, dtype=np.float32))

    def stop_playback(self) -> None:
        """Signal any active audio playback to stop immediately."""
        self._stop_playback.set()

    def play_pcm(
        self,
        samples: np.ndarray,
        sample_rate: int,
        *,
        interrupt_previous: bool = True,
    ) -> None:
        """Play mono/stereo float32 audio without overlapping previous speech."""
        if sd is None:
            raise RuntimeError("sounddevice is not installed.")

        if interrupt_previous:
            self._stop_playback.set()

        arr = np.asarray(samples, dtype=np.float32)
        if arr.size == 0:
            return
        if arr.ndim == 1:
            arr = arr[:, np.newaxis]
        channels = arr.shape[1]

        with self._playback_lock:
            self._stop_playback.clear()
            self._playing = True
            block_size = 2048
            try:
                with sd.OutputStream(
                    samplerate=int(sample_rate),
                    channels=channels,
                    dtype="float32",
                ) as out:
                    idx = 0
                    total = arr.shape[0]
                    while idx < total and not self._stop_playback.is_set():
                        end = min(idx + block_size, total)
                        out.write(arr[idx:end])
                        idx = end
            finally:
                self._playing = False
