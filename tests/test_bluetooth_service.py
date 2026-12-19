"""Tests for BluetoothService using MockSerialPort."""

import time

from hardware.mock_serial import MockSerialPort
from services.bluetooth_service import BluetoothService
from services.state_manager import StateManager


def _make_service(mock_port: MockSerialPort) -> tuple[StateManager, BluetoothService]:
    sm = StateManager(temperature_stale_seconds=10.0)
    bt = BluetoothService(
        sm,
        port="MOCK",
        ack_timeout=0.4,
        auto_reconnect=False,
        mock_mode=True,
        serial_factory=lambda _p, _b, _t: mock_port,
    )
    ok, _ = bt.connect()
    assert ok
    time.sleep(0.08)
    return sm, bt


def test_lamp_and_plug_ack_confirmation():
    mock = MockSerialPort(telemetry_interval_seconds=0.05)
    sm, bt = _make_service(mock)
    try:
        res1 = bt.send_lamp(True)
        assert res1.ok and res1.confirmed and res1.ack_received == "ACK:LAMP:1"
        assert sm.snapshot().lamp_on is True

        res2 = bt.send_plug(True)
        assert res2.ok and res2.confirmed and res2.ack_received == "ACK:PLUG:1"
        assert sm.snapshot().plug_on is True

        res3 = bt.send_lamp(False)
        assert res3.ok and res3.confirmed and res3.ack_received == "ACK:LAMP:0"
        assert sm.snapshot().lamp_on is False
    finally:
        bt.disconnect()


def test_ack_timeout_does_not_claim_success():
    mock = MockSerialPort(telemetry_interval_seconds=0.1)
    mock.drop_next_ack = True
    sm, bt = _make_service(mock)
    try:
        res = bt.send_lamp(True, timeout=0.25)
        assert not res.ok
        assert res.timed_out
        assert not res.confirmed
        assert sm.snapshot().lamp_on is None
    finally:
        bt.disconnect()


def test_malformed_lines_and_disconnect():
    mock = MockSerialPort(telemetry_interval_seconds=0.05)
    sm, bt = _make_service(mock)
    try:
        mock.inject_raw_line("GARBAGE:$$$")
        time.sleep(0.08)
        assert sm.snapshot().malformed_count >= 1
        assert bt.is_connected

        mock.simulate_disconnect()
        time.sleep(0.12)
        assert not bt.is_connected
        res = bt.send_plug(True)
        assert not res.ok
        assert not res.connected
    finally:
        bt.disconnect()


def test_temperature_limit_and_alarm():
    mock = MockSerialPort(initial_temp_c=32.0, telemetry_interval_seconds=0.05)
    sm, bt = _make_service(mock)
    try:
        res = bt.send_temperature_limit(30)
        assert res.ok
        assert not res.confirmed  # LIMIT has no ACK in firmware protocol
        time.sleep(0.08)
        snap = sm.snapshot()
        assert snap.temperature_limit_c == 30
        assert snap.alarm_active is True
    finally:
        bt.disconnect()
