"""Tests for StateManager thread-safe hardware state cache."""

from hardware.protocol import parse_line
from services.state_manager import StateManager


def test_initial_states_are_unknown():
    sm = StateManager(temperature_stale_seconds=5.0)
    snap = sm.snapshot(now=100.0)
    assert not snap.connected
    assert snap.lamp_on is None
    assert snap.plug_on is None
    assert snap.temperature_c is None
    assert snap.door_open is None
    assert snap.alarm_active is None
    assert snap.temperature_stale is True


def test_updates_and_staleness():
    sm = StateManager(temperature_stale_seconds=5.0)
    sm.set_connection(True, port="COM5", mock_mode=False)
    sm.apply_message(parse_line("TEMP:27.5"), now=10.0)
    sm.apply_message(parse_line("DOOR:OPEN"), now=10.0)
    sm.apply_message(parse_line("ACK:LAMP:1"), now=10.0)
    sm.apply_message(parse_line("ACK:PLUG:0"), now=10.0)
    sm.apply_message(parse_line("ALARM:1"), now=10.0)

    fresh = sm.snapshot(now=12.0)
    assert fresh.connected
    assert fresh.temperature_c == 27.5
    assert fresh.temperature_stale is False
    assert fresh.door_open is True
    assert fresh.lamp_on is True
    assert fresh.plug_on is False
    assert fresh.alarm_active is True

    stale = sm.snapshot(now=20.0)
    assert stale.temperature_stale is True
    assert stale.temperature_age_seconds == 10.0


def test_malformed_lines_increment_counter():
    sm = StateManager()
    sm.apply_message(parse_line("BAD_PACKET"))
    snap = sm.snapshot()
    assert snap.malformed_count == 1
    assert snap.temperature_c is None
