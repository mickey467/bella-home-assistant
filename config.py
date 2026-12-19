"""Centralized configuration for the Bella home assistant."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = BASE_DIR.parent

# Load .env from Bella/ first, then parent workspace root if present.
load_dotenv(BASE_DIR / ".env", override=False)
load_dotenv(PROJECT_ROOT / ".env", override=False)


def _env_bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _env_int(name: str, default: int) -> int:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    try:
        return int(raw.strip())
    except ValueError:
        return default


def _env_float(name: str, default: float) -> float:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    try:
        return float(raw.strip())
    except ValueError:
        return default


def resolve_piper_voice_path(configured_path: Optional[str] = None) -> Path:
    """Resolve the Piper ONNX voice file across standard project locations."""
    raw = (configured_path or os.getenv("PIPER_VOICE_PATH") or "").strip()
    candidates: list[Path] = []
    if raw:
        p = Path(raw)
        if p.is_absolute():
            candidates.append(p)
        else:
            candidates.append(BASE_DIR / p)
            candidates.append(PROJECT_ROOT / p)

    default_name = "en_US-lessac-medium.onnx"
    candidates.extend(
        [
            BASE_DIR / "assets" / default_name,
            BASE_DIR / default_name,
            PROJECT_ROOT / default_name,
        ]
    )

    for candidate in candidates:
        if candidate.exists():
            return candidate
    return candidates[0]


def _clean_api_key(raw: Optional[str]) -> str:
    key = (raw or "").strip().strip('"').strip("'").strip()
    if key.lower().startswith("bearer "):
        key = key[7:].strip()
    if key in {"", "your_openrouter_api_key_here"}:
        return ""
    return key


@dataclass(frozen=True)
class BellaConfig:
    """Application settings loaded from environment variables."""

    # OpenRouter / Agent
    openrouter_api_key: str
    openrouter_base_url: str
    openrouter_model: str
    openrouter_timeout_seconds: float
    openrouter_site_url: str
    openrouter_app_name: str

    # Bluetooth / Serial (HC-05 -> TM4C123 UART1)
    bluetooth_port: str
    bluetooth_baudrate: int
    serial_timeout_seconds: float
    command_ack_timeout_seconds: float
    temperature_stale_seconds: float
    auto_reconnect: bool
    reconnect_interval_seconds: float
    mock_mode: bool

    # Speech-to-Text (local Faster-Whisper)
    stt_model_size: str
    stt_device: str
    stt_compute_type: str
    stt_language: str
    sample_rate: int
    recording_duration_seconds: float
    max_recording_seconds: float

    # Text-to-Speech (local Piper)
    piper_voice_path: Path
    piper_config_path: Path
    tts_enabled: bool

    @classmethod
    def from_env(cls, mock_override: Optional[bool] = None) -> "BellaConfig":
        """Build configuration from environment variables with safe defaults."""
        voice_path = resolve_piper_voice_path()
        raw_cfg = (os.getenv("PIPER_CONFIG_PATH") or "").strip()
        if raw_cfg:
            cfg_candidate = Path(raw_cfg)
            if not cfg_candidate.is_absolute():
                cfg_candidate = (
                    BASE_DIR / cfg_candidate
                    if (BASE_DIR / cfg_candidate).exists()
                    else PROJECT_ROOT / cfg_candidate
                )
            config_path = cfg_candidate
        else:
            config_path = Path(f"{voice_path}.json")

        mock_mode = (
            mock_override
            if mock_override is not None
            else _env_bool("BELLA_MOCK_MODE", False)
        )

        return cls(
            openrouter_api_key=_clean_api_key(os.getenv("OPENROUTER_API_KEY")),
            openrouter_base_url=(
                os.getenv("OPENROUTER_BASE_URL") or "https://openrouter.ai/api/v1"
            ).strip(),
            openrouter_model=(
                os.getenv("OPENROUTER_MODEL") or "openai/gpt-4o-mini"
            ).strip(),
            openrouter_timeout_seconds=_env_float("OPENROUTER_TIMEOUT_SECONDS", 30.0),
            openrouter_site_url=(
                os.getenv("OPENROUTER_SITE_URL") or "http://localhost/bella"
            ).strip(),
            openrouter_app_name=(os.getenv("OPENROUTER_APP_NAME") or "Bella").strip(),
            bluetooth_port=(os.getenv("BLUETOOTH_PORT") or "").strip(),
            bluetooth_baudrate=_env_int("BLUETOOTH_BAUDRATE", 9600),
            serial_timeout_seconds=_env_float("SERIAL_TIMEOUT_SECONDS", 0.5),
            command_ack_timeout_seconds=_env_float("COMMAND_ACK_TIMEOUT_SECONDS", 3.0),
            temperature_stale_seconds=_env_float("TEMPERATURE_STALE_SECONDS", 10.0),
            auto_reconnect=_env_bool("BLUETOOTH_AUTO_RECONNECT", True),
            reconnect_interval_seconds=_env_float("BLUETOOTH_RECONNECT_INTERVAL", 3.0),
            mock_mode=mock_mode,
            stt_model_size=(os.getenv("STT_MODEL_SIZE") or "small").strip(),
            stt_device=(os.getenv("STT_DEVICE") or "cpu").strip(),
            stt_compute_type=(os.getenv("STT_COMPUTE_TYPE") or "int8").strip(),
            stt_language=(os.getenv("STT_LANGUAGE") or "en").strip(),
            sample_rate=_env_int("AUDIO_SAMPLE_RATE", 16000),
            recording_duration_seconds=_env_float("RECORDING_DURATION_SECONDS", 5.0),
            max_recording_seconds=_env_float("MAX_RECORDING_SECONDS", 15.0),
            piper_voice_path=voice_path,
            piper_config_path=config_path,
            tts_enabled=_env_bool("TTS_ENABLED", True),
        )
