"""Dedicated PySerial Bluetooth service for HC-05 <-> TM4C123 communication."""

from __future__ import annotations

import logging
import threading
import time
from collections import deque
from dataclasses import dataclass
from typing import Any, Callable, Optional, Protocol

from hardware.mock_serial import MockSerialPort
from hardware.protocol import (
    expected_lamp_ack,
    expected_plug_ack,
    format_lamp_command,
    format_limit_command,
    format_plug_command,
    format_status_command,
    parse_line,
)
from services.state_manager import HomeStateSnapshot, StateManager

try:
    import serial
    from serial.tools import list_ports
except ImportError:  # pragma: no cover - guarded for minimal test environments
    serial = None  # type: ignore[assignment]
    list_ports = None  # type: ignore[assignment]

logger = logging.getLogger(__name__)


class SerialPortLike(Protocol):
    """Minimal serial interface satisfied by serial.Serial and MockSerialPort."""

    is_open: bool

    def readline(self) -> bytes: ...

    def write(self, data: bytes) -> int: ...

    def close(self) -> None: ...


SerialFactory = Callable[[str, int, float], SerialPortLike]


@dataclass(frozen=True)
class CommandResult:
    """Outcome of sending a command over Bluetooth."""

    ok: bool
    command: str
    confirmed: bool
    connected: bool
    message: str
    ack_received: Optional[str] = None
    timed_out: bool = False


class BluetoothService:
    """Manages persistent Bluetooth Classic serial I/O with a single reader thread."""

    def __init__(
        self,
        state_manager: StateManager,
        *,
        port: str = "",
        baudrate: int = 9600,
        serial_timeout: float = 0.5,
        ack_timeout: float = 3.0,
        auto_reconnect: bool = True,
        reconnect_interval: float = 3.0,
        mock_mode: bool = False,
        serial_factory: Optional[SerialFactory] = None,
    ) -> None:
        self.state_manager = state_manager
        self._port = port.strip()
        self._baudrate = int(baudrate)
        self._serial_timeout = float(serial_timeout)
        self._ack_timeout = float(ack_timeout)
        self._auto_reconnect = bool(auto_reconnect)
        self._reconnect_interval = max(0.5, float(reconnect_interval))
        self._mock_mode = bool(mock_mode)
        self._serial_factory = serial_factory

        self._lifecycle_lock = threading.RLock()
        self._write_lock = threading.Lock()
        self._command_lock = threading.Lock()
        self._ack_cond = threading.Condition()

        self._serial: Optional[SerialPortLike] = None
        self._worker_thread: Optional[threading.Thread] = None
        self._stop_event = threading.Event()
        self._manual_disconnect = False

        self._ack_seq = 0
        self._ack_history: deque[tuple[int, str]] = deque(maxlen=64)

    @property
    def port(self) -> str:
        return self._port

    @property
    def mock_mode(self) -> bool:
        return self._mock_mode

    @property
    def is_connected(self) -> bool:
        with self._lifecycle_lock:
            return self._serial is not None and bool(getattr(self._serial, "is_open", False))

    @property
    def active_mock_port(self) -> Optional[MockSerialPort]:
        """Expose MockSerialPort instance when running in mock mode for UI/tests."""
        with self._lifecycle_lock:
            if isinstance(self._serial, MockSerialPort):
                return self._serial
            return None

    @staticmethod
    def list_available_ports() -> list[dict[str, str]]:
        """List available serial COM ports on this Windows machine."""
        if list_ports is None:
            return []
        ports: list[dict[str, str]] = []
        for info in list_ports.comports():
            ports.append(
                {
                    "device": str(info.device),
                    "description": str(info.description or ""),
                    "hwid": str(info.hwid or ""),
                }
            )
        return ports

    def configure(
        self,
        *,
        port: Optional[str] = None,
        baudrate: Optional[int] = None,
        mock_mode: Optional[bool] = None,
    ) -> None:
        """Update connection configuration before connecting."""
        with self._lifecycle_lock:
            if port is not None:
                self._port = port.strip()
            if baudrate is not None:
                self._baudrate = int(baudrate)
            if mock_mode is not None:
                self._mock_mode = bool(mock_mode)

    def _create_serial(self, port: str, baudrate: int, timeout: float) -> SerialPortLike:
        if self._serial_factory is not None:
            return self._serial_factory(port, baudrate, timeout)
        if self._mock_mode:
            return MockSerialPort(port=port or "MOCK", baudrate=baudrate, timeout=timeout)
        if serial is None:
            raise RuntimeError("pyserial is not installed.")
        if not port:
            raise ValueError("Bluetooth COM port is not configured.")
        return serial.Serial(
            port=port,
            baudrate=baudrate,
            timeout=timeout,
            write_timeout=max(1.0, timeout),
        )

    def connect(
        self,
        *,
        port: Optional[str] = None,
        baudrate: Optional[int] = None,
        mock_mode: Optional[bool] = None,
    ) -> tuple[bool, str]:
        """Open the Bluetooth serial connection and start the single reader thread."""
        with self._lifecycle_lock:
            self.disconnect()
            self.configure(port=port, baudrate=baudrate, mock_mode=mock_mode)

            target_port = "MOCK" if self._mock_mode else self._port
            try:
                ser = self._create_serial(target_port, self._baudrate, self._serial_timeout)
            except Exception as exc:
                msg = f"Failed to open Bluetooth port {target_port or '(unset)'}: {exc}"
                logger.warning(msg)
                self.state_manager.set_connection(
                    False,
                    port=target_port,
                    mock_mode=self._mock_mode,
                    error=msg,
                )
                return False, msg

            self._serial = ser
            self._manual_disconnect = False
            self._stop_event.clear()
            self.state_manager.set_connection(
                True,
                port=target_port,
                mock_mode=self._mock_mode,
                error=None,
            )
            self._worker_thread = threading.Thread(
                target=self._io_loop,
                name="Bella-BluetoothReader",
                daemon=True,
            )
            self._worker_thread.start()
            return True, f"Connected to {target_port}"

    def disconnect(self) -> None:
        """Close the serial port and stop the reader/reconnect thread cleanly."""
        with self._lifecycle_lock:
            self._manual_disconnect = True
            self._stop_event.set()
            ser = self._serial
            self._serial = None
            worker = self._worker_thread
            self._worker_thread = None

        if ser is not None:
            try:
                ser.close()
            except Exception:
                pass

        if worker is not None and worker.is_alive() and threading.current_thread() is not worker:
            worker.join(timeout=2.0)

        with self._ack_cond:
            self._ack_cond.notify_all()

        self.state_manager.set_connection(
            False,
            port="MOCK" if self._mock_mode else self._port,
            mock_mode=self._mock_mode,
            error=None,
        )

    def _close_current_serial(self) -> None:
        with self._lifecycle_lock:
            ser = self._serial
            self._serial = None
        if ser is not None:
            try:
                ser.close()
            except Exception:
                pass

    def _io_loop(self) -> None:
        """Single reader loop responsible for all serial reads and optional reconnects."""
        while not self._stop_event.is_set():
            with self._lifecycle_lock:
                ser = self._serial

            if ser is None or not getattr(ser, "is_open", False):
                if self._manual_disconnect or not self._auto_reconnect:
                    break
                if self._stop_event.wait(self._reconnect_interval):
                    break
                target_port = "MOCK" if self._mock_mode else self._port
                try:
                    new_ser = self._create_serial(
                        target_port, self._baudrate, self._serial_timeout
                    )
                    with self._lifecycle_lock:
                        if self._stop_event.is_set() or self._manual_disconnect:
                            new_ser.close()
                            break
                        self._serial = new_ser
                    self.state_manager.set_connection(
                        True,
                        port=target_port,
                        mock_mode=self._mock_mode,
                        error=None,
                    )
                    logger.info("Reconnected to Bluetooth port %s", target_port)
                except Exception as exc:
                    self.state_manager.set_connection(
                        False,
                        port=target_port,
                        mock_mode=self._mock_mode,
                        error=f"Reconnect failed: {exc}",
                    )
                continue

            try:
                raw_bytes = ser.readline()
            except Exception as exc:
                if self._stop_event.is_set() or self._manual_disconnect:
                    break
                err_msg = f"Bluetooth connection lost: {exc}"
                logger.warning(err_msg)
                self._close_current_serial()
                self.state_manager.set_connection(False, error=err_msg)
                with self._ack_cond:
                    self._ack_cond.notify_all()
                continue

            if not raw_bytes:
                continue

            if isinstance(raw_bytes, (bytes, bytearray)):
                line = raw_bytes.decode("ascii", errors="replace").strip()
            else:
                line = str(raw_bytes).strip()

            if not line:
                continue

            self._process_inbound_line(line)

    def _process_inbound_line(self, line: str) -> None:
        parsed = parse_line(line)
        if not parsed.is_valid:
            logger.debug("Ignoring malformed serial line %r: %s", line, parsed.error)
        self.state_manager.apply_message(parsed)

        if parsed.raw.startswith("ACK:"):
            with self._ack_cond:
                self._ack_seq += 1
                self._ack_history.append((self._ack_seq, parsed.raw))
                self._ack_cond.notify_all()

    def _write_raw(self, payload: str) -> None:
        with self._lifecycle_lock:
            ser = self._serial
        if ser is None or not getattr(ser, "is_open", False):
            raise ConnectionError("Bluetooth hardware is not connected.")
        data = payload.encode("ascii")
        with self._write_lock:
            ser.write(data)
            flush = getattr(ser, "flush", None)
            if callable(flush):
                flush()

    def _send_and_await_ack(
        self,
        command_payload: str,
        expected_ack: str,
        timeout: Optional[float] = None,
    ) -> CommandResult:
        cmd_clean = command_payload.strip()
        wait_timeout = self._ack_timeout if timeout is None else max(0.1, float(timeout))

        with self._command_lock:
            if not self.is_connected:
                return CommandResult(
                    ok=False,
                    command=cmd_clean,
                    confirmed=False,
                    connected=False,
                    message="Hardware communication is unavailable (Bluetooth not connected).",
                )

            with self._ack_cond:
                seq_before = self._ack_seq

            try:
                self._write_raw(command_payload)
            except Exception as exc:
                self._close_current_serial()
                err = f"Failed to send {cmd_clean}: {exc}"
                self.state_manager.set_connection(False, error=err)
                return CommandResult(
                    ok=False,
                    command=cmd_clean,
                    confirmed=False,
                    connected=False,
                    message=err,
                )

            deadline = time.monotonic() + wait_timeout
            with self._ack_cond:
                while True:
                    for seq, ack in self._ack_history:
                        if seq > seq_before and ack == expected_ack:
                            return CommandResult(
                                ok=True,
                                command=cmd_clean,
                                confirmed=True,
                                connected=True,
                                message=f"Confirmed {expected_ack}.",
                                ack_received=ack,
                            )

                    if not self.is_connected:
                        return CommandResult(
                            ok=False,
                            command=cmd_clean,
                            confirmed=False,
                            connected=False,
                            message="Bluetooth disconnected before confirmation was received.",
                        )

                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        return CommandResult(
                            ok=False,
                            command=cmd_clean,
                            confirmed=False,
                            connected=True,
                            message=(
                                f"Timed out waiting for {expected_ack} after {wait_timeout:.1f}s."
                            ),
                            timed_out=True,
                        )
                    self._ack_cond.wait(timeout=remaining)

    def send_lamp(self, on: bool, timeout: Optional[float] = None) -> CommandResult:
        """Send LAMP:1 or LAMP:0 and wait for matching ACK."""
        return self._send_and_await_ack(
            format_lamp_command(on),
            expected_lamp_ack(on),
            timeout=timeout,
        )

    def send_plug(self, on: bool, timeout: Optional[float] = None) -> CommandResult:
        """Send PLUG:1 or PLUG:0 and wait for matching ACK."""
        return self._send_and_await_ack(
            format_plug_command(on),
            expected_plug_ack(on),
            timeout=timeout,
        )

    def send_temperature_limit(self, limit_c: int) -> CommandResult:
        """Validate and transmit LIMIT:<n> (protocol defines no ACK for LIMIT)."""
        payload = format_limit_command(limit_c)
        cmd_clean = payload.strip()
        with self._command_lock:
            if not self.is_connected:
                return CommandResult(
                    ok=False,
                    command=cmd_clean,
                    confirmed=False,
                    connected=False,
                    message="Hardware communication is unavailable (Bluetooth not connected).",
                )
            try:
                self._write_raw(payload)
            except Exception as exc:
                self._close_current_serial()
                err = f"Failed to send {cmd_clean}: {exc}"
                self.state_manager.set_connection(False, error=err)
                return CommandResult(
                    ok=False,
                    command=cmd_clean,
                    confirmed=False,
                    connected=False,
                    message=err,
                )

            self.state_manager.record_temperature_limit_sent(limit_c)
            return CommandResult(
                ok=True,
                command=cmd_clean,
                confirmed=False,
                connected=True,
                message=(
                    f"Sent {cmd_clean} to microcontroller (firmware protocol has no ACK for LIMIT)."
                ),
            )

    def request_status(self, settle_seconds: float = 0.25) -> tuple[CommandResult, HomeStateSnapshot]:
        """Transmit STATUS? and return the latest synchronized state snapshot."""
        payload = format_status_command()
        cmd_clean = payload.strip()
        with self._command_lock:
            if not self.is_connected:
                snap = self.state_manager.snapshot()
                return (
                    CommandResult(
                        ok=False,
                        command=cmd_clean,
                        confirmed=False,
                        connected=False,
                        message="Hardware communication is unavailable (Bluetooth not connected).",
                    ),
                    snap,
                )
            try:
                self._write_raw(payload)
            except Exception as exc:
                self._close_current_serial()
                err = f"Failed to send {cmd_clean}: {exc}"
                self.state_manager.set_connection(False, error=err)
                return (
                    CommandResult(
                        ok=False,
                        command=cmd_clean,
                        confirmed=False,
                        connected=False,
                        message=err,
                    ),
                    self.state_manager.snapshot(),
                )

        if settle_seconds > 0:
            time.sleep(min(settle_seconds, 1.0))

        return (
            CommandResult(
                ok=True,
                command=cmd_clean,
                confirmed=True,
                connected=True,
                message="Status query sent.",
            ),
            self.state_manager.snapshot(),
        )
