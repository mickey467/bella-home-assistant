"""Tests for TM4C123 + HC-05 ASCII serial protocol parsing and formatting."""

import pytest

from hardware.protocol import (
    MessageKind,
    expected_lamp_ack,
    expected_plug_ack,
    format_lamp_command,
    format_limit_command,
    format_plug_command,
    format_status_command,
    parse_line,
)


def test_command_formatting():
    assert format_lamp_command(True) == "LAMP:1\n"
    assert format_lamp_command(False) == "LAMP:0\n"
    assert format_plug_command(True) == "PLUG:1\n"
    assert format_plug_command(False) == "PLUG:0\n"
    assert format_limit_command(30) == "LIMIT:30\n"
    assert format_status_command() == "STATUS?\n"
    assert expected_lamp_ack(True) == "ACK:LAMP:1"
    assert expected_lamp_ack(False) == "ACK:LAMP:0"
    assert expected_plug_ack(True) == "ACK:PLUG:1"
    assert expected_plug_ack(False) == "ACK:PLUG:0"


@pytest.mark.parametrize("bad_limit", [-1, 101, True, False, 30.5, "30"])
def test_limit_validation_rejects_invalid_values(bad_limit):
    with pytest.raises(ValueError):
        format_limit_command(bad_limit)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("line", "expected_kind", "expected_value"),
    [
        ("TEMP:27.5", MessageKind.TEMP, 27.5),
        ("TEMP: 31.0\r\n", MessageKind.TEMP, 31.0),
        ("DOOR:OPEN", MessageKind.DOOR, True),
        ("DOOR:CLOSED", MessageKind.DOOR, False),
        ("ALARM:1", MessageKind.ALARM, True),
        ("ALARM:0", MessageKind.ALARM, False),
        ("ACK:LAMP:1", MessageKind.ACK_LAMP, True),
        ("ACK:LAMP:0", MessageKind.ACK_LAMP, False),
        ("ACK:PLUG:1", MessageKind.ACK_PLUG, True),
        ("ACK:PLUG:0", MessageKind.ACK_PLUG, False),
    ],
)
def test_parse_valid_lines(line, expected_kind, expected_value):
    msg = parse_line(line)
    assert msg.is_valid
    assert msg.kind == expected_kind
    assert msg.value == expected_value


@pytest.mark.parametrize(
    "bad_line",
    [
        "",
        "   ",
        "TEMP:notanumber",
        "TEMP:nan",
        "TEMP:inf",
        "TEMP:999.0",
        "DOOR:MAYBE",
        "ACK:LIMIT:30",
        "RANDOM_NOISE",
    ],
)
def test_parse_malformed_lines(bad_line):
    msg = parse_line(bad_line)
    assert not msg.is_valid
    assert msg.kind == MessageKind.UNKNOWN
