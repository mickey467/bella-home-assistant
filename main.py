"""Application entrypoint for Bella (GUI, text CLI, and voice CLI modes)."""

from __future__ import annotations

import argparse
import logging
import sys

from agent.bella_agent import BellaAgent, verify_model_tool_support
from agent.tools import BellaTools
from config import BellaConfig
from services.audio_service import AudioService
from services.bluetooth_service import BluetoothService
from services.state_manager import StateManager
from services.stt_service import STTService
from services.tts_service import TTSService


def configure_logging(verbose: bool = False) -> None:
    level = logging.DEBUG if verbose else logging.INFO
    logging.basicConfig(
        level=level,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )


def build_services(config: BellaConfig):
    """Instantiate core application services with strict separation of concerns."""
    state_manager = StateManager(
        temperature_stale_seconds=config.temperature_stale_seconds
    )
    bluetooth = BluetoothService(
        state_manager,
        port=config.bluetooth_port,
        baudrate=config.bluetooth_baudrate,
        serial_timeout=config.serial_timeout_seconds,
        ack_timeout=config.command_ack_timeout_seconds,
        auto_reconnect=config.auto_reconnect,
        reconnect_interval=config.reconnect_interval_seconds,
        mock_mode=config.mock_mode,
    )
    tools = BellaTools(
        bluetooth,
        command_timeout=config.command_ack_timeout_seconds,
    )
    agent = BellaAgent(config, tools)
    audio = AudioService(
        sample_rate=config.sample_rate,
        max_recording_seconds=config.max_recording_seconds,
    )
    stt = STTService(
        model_size=config.stt_model_size,
        device=config.stt_device,
        compute_type=config.stt_compute_type,
        language=config.stt_language,
        sample_rate=config.sample_rate,
    )
    tts = TTSService(
        voice_path=config.piper_voice_path,
        config_path=config.piper_config_path,
        audio_service=audio,
    )
    return state_manager, bluetooth, agent, audio, stt, tts


def run_text_cli(config: BellaConfig) -> int:
    """Stage 4 text-based Bella CLI for testing tools and agent without voice."""
    _, bluetooth, agent, _, _, _ = build_services(config)
    if config.mock_mode or config.bluetooth_port:
        ok, msg = bluetooth.connect()
        print(f"[Bluetooth] {msg}" if ok else f"[Bluetooth Warning] {msg}")
    else:
        print("[Bluetooth] No port configured. Running disconnected (use --mock or set BLUETOOTH_PORT).")

    print("Bella Text CLI ready. Type a command, or 'exit' to quit.")
    try:
        while True:
            try:
                user_text = input("\nYou > ").strip()
            except (EOFError, KeyboardInterrupt):
                break
            if not user_text:
                continue
            if user_text.lower() in {"exit", "quit"}:
                break
            response = agent.run_turn(user_text)
            if response.tool_executions:
                for ex in response.tool_executions:
                    print(f"  [Tool] {ex.name}({ex.arguments}) -> {ex.result}")
            print(f"Bella > {response.text}")
    finally:
        bluetooth.disconnect()
    return 0


def run_voice_cli(config: BellaConfig) -> int:
    """Stage 5 voice-integrated CLI (Faster-Whisper STT -> BellaAgent -> Piper TTS)."""
    _, bluetooth, agent, audio, stt, tts = build_services(config)
    if config.mock_mode or config.bluetooth_port:
        ok, msg = bluetooth.connect()
        print(f"[Bluetooth] {msg}" if ok else f"[Bluetooth Warning] {msg}")

    print("Bella Voice CLI ready.")
    print("Press ENTER to record voice, type text directly, or type 'exit' to quit.")
    try:
        while True:
            try:
                entry = input("\n[ENTER=Speak | text] > ").strip()
            except (EOFError, KeyboardInterrupt):
                break
            if entry.lower() in {"exit", "quit"}:
                break

            if entry:
                transcript = entry
            else:
                print(
                    f"Recording for {config.recording_duration_seconds:.1f}s "
                    f"at {config.sample_rate} Hz..."
                )
                samples = audio.record_seconds(config.recording_duration_seconds)
                stt_result = stt.transcribe(samples)
                transcript = stt_result.text.strip()
                print(f"Heard > {transcript or '(silence)'}")
                if not transcript:
                    continue

            response = agent.run_turn(transcript)
            if response.tool_executions:
                for ex in response.tool_executions:
                    print(f"  [Tool] {ex.name} -> {ex.result}")
            print(f"Bella > {response.text}")
            if config.tts_enabled:
                ok, err = tts.speak(response.text)
                if not ok and err:
                    print(f"  [TTS Warning] {err}")
    finally:
        tts.stop()
        bluetooth.disconnect()
    return 0


def run_gui(config: BellaConfig) -> int:
    """Stage 6 full PySide6 desktop application."""
    from PySide6.QtWidgets import QApplication

    from ui.main_window import BellaMainWindow

    app = QApplication(sys.argv)
    app.setApplicationName("Bella")

    state_manager, bluetooth, agent, audio, stt, tts = build_services(config)
    window = BellaMainWindow(
        config=config,
        state_manager=state_manager,
        bluetooth=bluetooth,
        agent=agent,
        audio=audio,
        stt=stt,
        tts=tts,
    )
    window.show()
    return app.exec()


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Bella Smart Home Assistant")
    parser.add_argument("--cli", action="store_true", help="Run text-only CLI mode (Stage 4)")
    parser.add_argument(
        "--voice-cli",
        action="store_true",
        help="Run voice + text CLI mode (Stage 5)",
    )
    parser.add_argument(
        "--mock",
        action="store_true",
        help="Use mock TM4C123/HC-05 hardware instead of a physical COM port",
    )
    parser.add_argument("--port", type=str, default=None, help="Override Bluetooth COM port")
    parser.add_argument(
        "--verify-model",
        action="store_true",
        help="Verify configured OpenRouter model supports tool calling and exit",
    )
    parser.add_argument("--verbose", action="store_true", help="Enable debug logging")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv if argv is not None else sys.argv[1:])
    configure_logging(verbose=args.verbose)
    config = BellaConfig.from_env(mock_override=True if args.mock else None)

    if args.port:
        config = BellaConfig(**{**config.__dict__, "bluetooth_port": args.port.strip()})

    if args.verify_model:
        ok, msg = verify_model_tool_support(
            config.openrouter_model,
            base_url=config.openrouter_base_url,
        )
        print(msg)
        return 0 if ok else 1

    if args.cli:
        return run_text_cli(config)
    if args.voice_cli:
        return run_voice_cli(config)
    return run_gui(config)


if __name__ == "__main__":
    raise SystemExit(main())
