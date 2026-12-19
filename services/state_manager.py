"""Thread-safe hardware state cache synchronized with Bluetooth updates."""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from typing import Callable, Optional

from hardware.protocol import MessageKind, ParsedMessage


@dataclass(frozen=True)
class HomeStateSnapshot:
    """Immutable snapshot of the latest known hardware and connection state."""

    connected: bool
    port: str
    mock_mode: bool
    lamp_on: Optional[bool]
    lamp_updated_at: Optional[float]
    plug_on: Optional[bool]
    plug_updated_at: Optional[float]
    temperature_c: Optional[float]
    temperature_updated_at: Optional[float]
    temperature_age_seconds: Optional[float]
    temperature_stale: bool
    door_open: Optional[bool]
    door_updated_at: Optional[float]
    alarm_active: Optional[bool]
    alarm_updated_at: Optional[float]
    temperature_limit_c: Optional[int]
    last_rx_at: Optional[float]
    last_error: Optional[str]
    malformed_count: int


StateListener = Callable[[HomeStateSnapshot], None]


class StateManager:
    """Maintains the latest confirmed hardware state with thread safety."""

    def __init__(self, temperature_stale_seconds: float = 10.0) -> None:
        self._lock = threading.RLock()
        self._temperature_stale_seconds = max(1.0, float(temperature_stale_seconds))
        self._listeners: list[StateListener] = []

        self._connected: bool = False
        self._port: str = ""
        self._mock_mode: bool = False
        self._lamp_on: Optional[bool] = None
        self._lamp_updated_at: Optional[float] = None
        self._plug_on: Optional[bool] = None
        self._plug_updated_at: Optional[float] = None
        self._temperature_c: Optional[float] = None
        self._temperature_updated_at: Optional[float] = None
        self._door_open: Optional[bool] = None
        self._door_updated_at: Optional[float] = None
        self._alarm_active: Optional[bool] = None
        self._alarm_updated_at: Optional[float] = None
        self._temperature_limit_c: Optional[int] = None
        self._last_rx_at: Optional[float] = None
        self._last_error: Optional[str] = None
        self._malformed_count: int = 0

    def subscribe(self, listener: StateListener) -> None:
        """Register a callback invoked whenever state changes."""
        with self._lock:
            if listener not in self._listeners:
                self._listeners.append(listener)

    def unsubscribe(self, listener: StateListener) -> None:
        """Remove a previously registered state listener."""
        with self._lock:
            if listener in self._listeners:
                self._listeners.remove(listener)

    def _notify(self) -> None:
        snap = self.snapshot()
        with self._lock:
            listeners = list(self._listeners)
        for listener in listeners:
            try:
                listener(snap)
            except Exception:
                # Listener errors must never disrupt serial state updates.
                pass

    def set_connection(
        self,
        connected: bool,
        *,
        port: Optional[str] = None,
        mock_mode: Optional[bool] = None,
        error: Optional[str] = None,
    ) -> None:
        """Update connection metadata."""
        with self._lock:
            self._connected = connected
            if port is not None:
                self._port = port
            if mock_mode is not None:
                self._mock_mode = mock_mode
            self._last_error = error
        self._notify()

    def record_error(self, error: str) -> None:
        """Record a non-fatal or connection error message."""
        with self._lock:
            self._last_error = error
        self._notify()

    def record_temperature_limit_sent(self, limit_c: int) -> None:
        """Record the most recent temperature limit command transmitted."""
        with self._lock:
            self._temperature_limit_c = limit_c
        self._notify()

    def apply_message(self, message: ParsedMessage, now: Optional[float] = None) -> None:
        """Apply a parsed inbound firmware message to cached state."""
        ts = time.monotonic() if now is None else now
        with self._lock:
            if not message.is_valid:
                self._malformed_count += 1
            else:
                self._last_rx_at = ts
                if message.kind == MessageKind.TEMP:
                    self._temperature_c = float(message.value)  # type: ignore[arg-type]
                    self._temperature_updated_at = ts
                elif message.kind == MessageKind.DOOR:
                    self._door_open = bool(message.value)
                    self._door_updated_at = ts
                elif message.kind == MessageKind.ALARM:
                    self._alarm_active = bool(message.value)
                    self._alarm_updated_at = ts
                elif message.kind == MessageKind.ACK_LAMP:
                    self._lamp_on = bool(message.value)
                    self._lamp_updated_at = ts
                elif message.kind == MessageKind.ACK_PLUG:
                    self._plug_on = bool(message.value)
                    self._plug_updated_at = ts
        self._notify()

    def snapshot(self, now: Optional[float] = None) -> HomeStateSnapshot:
        """Return an immutable snapshot including temperature staleness."""
        ts = time.monotonic() if now is None else now
        with self._lock:
            temp_age: Optional[float] = None
            temp_stale = True
            if self._temperature_updated_at is not None:
                temp_age = max(0.0, ts - self._temperature_updated_at)
                temp_stale = temp_age > self._temperature_stale_seconds

            return HomeStateSnapshot(
                connected=self._connected,
                port=self._port,
                mock_mode=self._mock_mode,
                lamp_on=self._lamp_on,
                lamp_updated_at=self._lamp_updated_at,
                plug_on=self._plug_on,
                plug_updated_at=self._plug_updated_at,
                temperature_c=self._temperature_c,
                temperature_updated_at=self._temperature_updated_at,
                temperature_age_seconds=temp_age,
                temperature_stale=temp_stale,
                door_open=self._door_open,
                door_updated_at=self._door_updated_at,
                alarm_active=self._alarm_active,
                alarm_updated_at=self._alarm_updated_at,
                temperature_limit_c=self._temperature_limit_c,
                last_rx_at=self._last_rx_at,
                last_error=self._last_error,
                malformed_count=self._malformed_count,
            )
