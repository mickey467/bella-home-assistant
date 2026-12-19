"""In-memory mock serial port simulating TM4C123GH6PM + HC-05 firmware."""

from __future__ import annotations

import queue
import threading
import time
from typing import Optional


class MockSerialPort:
    """Thread-safe serial-compatible mock of the TM4C123 Bluetooth UART1 link."""

    def __init__(
        self,
        port: str = "MOCK",
        baudrate: int = 9600,
        timeout: Optional[float] = 0.5,
        *,
        initial_temp_c: float = 26.5,
        initial_door_open: bool = False,
        initial_lamp_on: bool = False,
        initial_plug_on: bool = False,
        initial_limit_c: int = 30,
        telemetry_interval_seconds: float = 1.0,
    ) -> None:
        self.port = port
        self.baudrate = baudrate
        self.timeout = timeout
        self.is_open = True

        self._state_lock = threading.RLock()
        self._rx_queue: queue.Queue[Optional[bytes]] = queue.Queue()
        self._tx_buffer = ""
        self._stop_event = threading.Event()

        self.lamp_on = initial_lamp_on
        self.plug_on = initial_plug_on
        self.door_open = initial_door_open
        self.temperature_c = float(initial_temp_c)
        self.temperature_limit_c = int(initial_limit_c)
        self.alarm_active = self.temperature_c >= self.temperature_limit_c
        self.drop_next_ack = False
        self.sent_commands: list[str] = []

        self._telemetry_interval = max(0.02, float(telemetry_interval_seconds))
        self._telemetry_thread = threading.Thread(
            target=self._telemetry_loop,
            name="MockTM4C-Telemetry",
            daemon=True,
        )
        self._telemetry_thread.start()

        # Emit initial readings shortly after connecting just like live firmware.
        self._enqueue_line(f"TEMP:{self.temperature_c:.1f}")
        self._enqueue_line("DOOR:OPEN" if self.door_open else "DOOR:CLOSED")

    def _enqueue_line(self, line: str) -> None:
        if self.is_open:
            self._rx_queue.put(f"{line}\n".encode("ascii"))

    def _telemetry_loop(self) -> None:
        while not self._stop_event.wait(self._telemetry_interval):
            with self._state_lock:
                if not self.is_open:
                    break
                temp = self.temperature_c
            self._enqueue_line(f"TEMP:{temp:.1f}")

    def readline(self) -> bytes:
        """Read one newline-terminated line, honoring timeout."""
        if not self.is_open:
            raise OSError("Mock serial port is closed")
        timeout = 0.5 if self.timeout is None else self.timeout
        try:
            item = self._rx_queue.get(timeout=timeout)
        except queue.Empty:
            if not self.is_open:
                raise OSError("Mock serial port disconnected")
            return b""
        if item is None:
            raise OSError("Mock serial port disconnected")
        return item

    def write(self, data: bytes) -> int:
        """Accept outbound ASCII commands and simulate TM4C123 responses."""
        if not self.is_open:
            raise OSError("Mock serial port is closed")

        text = data.decode("ascii", errors="replace")
        with self._state_lock:
            self._tx_buffer += text
            while "\n" in self._tx_buffer:
                raw_cmd, self._tx_buffer = self._tx_buffer.split("\n", 1)
                cmd = raw_cmd.strip()
                if cmd:
                    self._handle_command(cmd)
        return len(data)

    def flush(self) -> None:
        """No-op flush for pyserial interface compatibility."""

    def _handle_command(self, cmd: str) -> None:
        self.sent_commands.append(cmd)

        if cmd == "LAMP:1":
            self.lamp_on = True
            if self.drop_next_ack:
                self.drop_next_ack = False
                return
            self._enqueue_line("ACK:LAMP:1")
            return

        if cmd == "LAMP:0":
            self.lamp_on = False
            if self.drop_next_ack:
                self.drop_next_ack = False
                return
            self._enqueue_line("ACK:LAMP:0")
            return

        if cmd == "PLUG:1":
            self.plug_on = True
            if self.drop_next_ack:
                self.drop_next_ack = False
                return
            self._enqueue_line("ACK:PLUG:1")
            return

        if cmd == "PLUG:0":
            self.plug_on = False
            if self.drop_next_ack:
                self.drop_next_ack = False
                return
            self._enqueue_line("ACK:PLUG:0")
            return

        if cmd.startswith("LIMIT:"):
            try:
                limit = int(cmd.split(":", 1)[1].strip())
            except ValueError:
                return
            self.temperature_limit_c = limit
            self.alarm_active = self.temperature_c >= self.temperature_limit_c
            self._enqueue_line("ALARM:1" if self.alarm_active else "ALARM:0")
            return

        if cmd == "STATUS?":
            self._enqueue_line(f"TEMP:{self.temperature_c:.1f}")
            self._enqueue_line("DOOR:OPEN" if self.door_open else "DOOR:CLOSED")
            self._enqueue_line("ALARM:1" if self.alarm_active else "ALARM:0")
            self._enqueue_line("ACK:LAMP:1" if self.lamp_on else "ACK:LAMP:0")
            self._enqueue_line("ACK:PLUG:1" if self.plug_on else "ACK:PLUG:0")

    def set_temperature(self, temp_c: float) -> None:
        """Simulate a temperature change on the LM35 sensor."""
        with self._state_lock:
            self.temperature_c = float(temp_c)
            new_alarm = self.temperature_c >= self.temperature_limit_c
            alarm_changed = new_alarm != self.alarm_active
            self.alarm_active = new_alarm
            self._enqueue_line(f"TEMP:{self.temperature_c:.1f}")
            if alarm_changed:
                self._enqueue_line("ALARM:1" if self.alarm_active else "ALARM:0")

    def set_door_open(self, is_open: bool) -> None:
        """Simulate a magnetic door switch state change."""
        with self._state_lock:
            if bool(is_open) != self.door_open:
                self.door_open = bool(is_open)
                self._enqueue_line("DOOR:OPEN" if self.door_open else "DOOR:CLOSED")

    def inject_raw_line(self, line: str) -> None:
        """Inject an arbitrary line (including malformed data) for testing."""
        self._enqueue_line(line)

    def simulate_disconnect(self) -> None:
        """Simulate abrupt HC-05 link loss."""
        self.close()

    def close(self) -> None:
        """Close the mock serial port and stop telemetry."""
        with self._state_lock:
            if not self.is_open:
                return
            self.is_open = False
        self._stop_event.set()
        self._rx_queue.put(None)
        if self._telemetry_thread.is_alive() and threading.current_thread() is not self._telemetry_thread:
            self._telemetry_thread.join(timeout=0.5)
