"""Tests for Bella's 11 validated hardware tools."""

import time

from agent.tools import BellaTools
from hardware.mock_serial import MockSerialPort
from services.bluetooth_service import BluetoothService
from services.state_manager import StateManager


def _connected_tools(
    *,
    initial_temp_c: float = 27.5,
    initial_door_open: bool = True,
    stale_seconds: float = 10.0,
) -> tuple[MockSerialPort, StateManager, BluetoothService, BellaTools]:
    mock = MockSerialPort(
        initial_temp_c=initial_temp_c,
        initial_door_open=initial_door_open,
        telemetry_interval_seconds=0.05,
    )
    sm = StateManager(temperature_stale_seconds=stale_seconds)
    bt = BluetoothService(
        sm,
        port="MOCK",
        ack_timeout=0.4,
        auto_reconnect=False,
        mock_mode=True,
        serial_factory=lambda _p, _b, _t: mock,
    )
    ok, _ = bt.connect()
    assert ok
    time.sleep(0.1)
    tools = BellaTools(bt, command_timeout=0.4)
    return mock, sm, bt, tools


def test_all_11_tools_registered():
    sm = StateManager()
    bt = BluetoothService(sm, mock_mode=True)
    tools = BellaTools(bt)
    expected = {
        "turn_on_lamp",
        "turn_off_lamp",
        "get_lamp_status",
        "turn_on_plug",
        "turn_off_plug",
        "get_plug_status",
        "get_temperature",
        "get_door_status",
        "set_temperature_limit",
        "get_home_status",
        "turn_off_everything",
    }
    assert set(tools.definitions.keys()) == expected
    assert len(tools.openai_tools()) == 11


def test_all_tools_with_mock_hardware():
    mock, _sm, bt, tools = _connected_tools()
    try:
        assert tools.execute("turn_on_lamp", {})["ok"] is True
        assert tools.execute("get_lamp_status", {})["state"] == "on"

        assert tools.execute("turn_on_plug", {})["ok"] is True
        assert tools.execute("get_plug_status", {})["state"] == "on"

        temp = tools.execute("get_temperature", {})
        assert temp["ok"] is True
        assert temp["temperature_c"] == 27.5
        assert temp["stale"] is False

        door = tools.execute("get_door_status", {})
        assert door["ok"] is True
        assert door["door"] == "open"

        mock.set_door_open(False)
        time.sleep(0.08)
        assert tools.execute("get_door_status", {})["door"] == "closed"

        limit = tools.execute("set_temperature_limit", {"limit_celsius": 30})
        assert limit["ok"] is True
        assert limit["limit_celsius"] == 30

        status = tools.execute("get_home_status", {})
        assert status["ok"] is True
        assert status["lamp"] == "on"
        assert status["power_plug"] == "on"
        assert status["door"] == "closed"

        off_all = tools.execute("turn_off_everything", {})
        assert off_all["ok"] is True
        assert off_all["lamp"]["state"] == "off"
        assert off_all["power_plug"]["state"] == "off"
    finally:
        bt.disconnect()


def test_argument_validation_and_safety():
    _mock, _sm, bt, tools = _connected_tools()
    try:
        assert tools.execute("unknown_gpio_tool", {})["ok"] is False
        assert tools.execute("turn_on_lamp", {"pin": "PA2"})["ok"] is False
        assert tools.execute("set_temperature_limit", {"limit_celsius": True})["ok"] is False
        assert tools.execute("set_temperature_limit", {"limit_celsius": 250})["ok"] is False
        assert (
            tools.execute("set_temperature_limit", {"limit_celsius": "30;LAMP:1"})["ok"]
            is False
        )
        assert tools.execute("turn_on_lamp", "{bad json")["ok"] is False
    finally:
        bt.disconnect()


def test_disconnected_and_stale_behavior():
    sm = StateManager(temperature_stale_seconds=1.0)
    bt = BluetoothService(sm, mock_mode=True, auto_reconnect=False)
    tools = BellaTools(bt)

    res = tools.execute("get_temperature", {})
    assert res["ok"] is False
    assert res["connected"] is False

    res_lamp = tools.execute("turn_on_lamp", {})
    assert res_lamp["ok"] is False
    assert res_lamp["connected"] is False
