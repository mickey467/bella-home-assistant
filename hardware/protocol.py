"""ASCII newline-terminated serial protocol for TM4C123GH6PM + HC-05."""

from __future__ import annotations

import math
from dataclasses import dataclass
from enum import Enum
from typing import Optional

MIN_TEMP_LIMIT_C = 0
MAX_TEMP_LIMIT_C = 100
MIN_VALID_LM35_C = -55.0
MAX_VALID_LM35_C = 150.0


class MessageKind(str, Enum):
    """Supported inbound message types from the TM4C123 firmware."""

    TEMP = "TEMP"
    DOOR = "DOOR"
    ALARM = "ALARM"
    ACK_LAMP = "ACK_LAMP"
    ACK_PLUG = "ACK_PLUG"
    UNKNOWN = "UNKNOWN"


@dataclass(frozen=True)
class ParsedMessage:
    """Structured result of parsing one inbound serial line."""

    kind: MessageKind
    raw: str
    value: Optional[object] = None
    error: Optional[str] = None

    @property
    def is_valid(self) -> bool:
        return self.kind != MessageKind.UNKNOWN and self.error is None


def format_lamp_command(on: bool) -> str:
    """Format the lamp relay control command."""
    return "LAMP:1\n" if on else "LAMP:0\n"


def format_plug_command(on: bool) -> str:
    """Format the power plug relay control command."""
    return "PLUG:1\n" if on else "PLUG:0\n"


def format_limit_command(limit_c: int) -> str:
    """Validate and format the temperature threshold command."""
    if isinstance(limit_c, bool) or not isinstance(limit_c, int):
        raise ValueError("Temperature limit must be an integer in degrees Celsius.")
    if not (MIN_TEMP_LIMIT_C <= limit_c <= MAX_TEMP_LIMIT_C):
        raise ValueError(
            f"Temperature limit must be between {MIN_TEMP_LIMIT_C} and {MAX_TEMP_LIMIT_C} C."
        )
    return f"LIMIT:{limit_c}\n"


def format_status_command() -> str:
    """Format the status query command."""
    return "STATUS?\n"


def expected_lamp_ack(on: bool) -> str:
    """Return the expected ACK payload for a lamp command."""
    return "ACK:LAMP:1" if on else "ACK:LAMP:0"


def expected_plug_ack(on: bool) -> str:
    """Return the expected ACK payload for a plug command."""
    return "ACK:PLUG:1" if on else "ACK:PLUG:0"


def parse_line(line: str) -> ParsedMessage:
    """Parse one ASCII line emitted by the TM4C123 firmware."""
    cleaned = line.strip()
    if not cleaned:
        return ParsedMessage(kind=MessageKind.UNKNOWN, raw=line, error="Empty line")

    if cleaned == "DOOR:OPEN":
        return ParsedMessage(kind=MessageKind.DOOR, raw=cleaned, value=True)
    if cleaned == "DOOR:CLOSED":
        return ParsedMessage(kind=MessageKind.DOOR, raw=cleaned, value=False)

    if cleaned == "ALARM:1":
        return ParsedMessage(kind=MessageKind.ALARM, raw=cleaned, value=True)
    if cleaned == "ALARM:0":
        return ParsedMessage(kind=MessageKind.ALARM, raw=cleaned, value=False)

    if cleaned == "ACK:LAMP:1":
        return ParsedMessage(kind=MessageKind.ACK_LAMP, raw=cleaned, value=True)
    if cleaned == "ACK:LAMP:0":
        return ParsedMessage(kind=MessageKind.ACK_LAMP, raw=cleaned, value=False)

    if cleaned == "ACK:PLUG:1":
        return ParsedMessage(kind=MessageKind.ACK_PLUG, raw=cleaned, value=True)
    if cleaned == "ACK:PLUG:0":
        return ParsedMessage(kind=MessageKind.ACK_PLUG, raw=cleaned, value=False)

    if cleaned.startswith("TEMP:"):
        raw_temp = cleaned[5:].strip()
        try:
            temp_val = float(raw_temp)
        except ValueError:
            return ParsedMessage(
                kind=MessageKind.UNKNOWN,
                raw=cleaned,
                error=f"Malformed temperature value: {raw_temp!r}",
            )
        if not math.isfinite(temp_val) or not (
            MIN_VALID_LM35_C <= temp_val <= MAX_VALID_LM35_C
        ):
            return ParsedMessage(
                kind=MessageKind.UNKNOWN,
                raw=cleaned,
                error=f"Out-of-range temperature reading: {temp_val}",
            )
        return ParsedMessage(kind=MessageKind.TEMP, raw=cleaned, value=temp_val)

    return ParsedMessage(
        kind=MessageKind.UNKNOWN,
        raw=cleaned,
        error=f"Unrecognized message: {cleaned!r}",
    )
