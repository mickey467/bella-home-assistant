"""Tests for BellaAgent OpenRouter tool-calling loop and error handling."""

from types import SimpleNamespace
import time

from agent.bella_agent import BellaAgent
from agent.tools import BellaTools
from config import BellaConfig
from hardware.mock_serial import MockSerialPort
from services.bluetooth_service import BluetoothService
from services.state_manager import StateManager


def _make_config(api_key: str = "test-secret-key") -> BellaConfig:
    base = BellaConfig.from_env(mock_override=True)
    return BellaConfig(**{**base.__dict__, "openrouter_api_key": api_key})


class _FakeCompletions:
    def __init__(self, responses):
        self._responses = list(responses)
        self.calls = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        next_item = self._responses.pop(0)
        if isinstance(next_item, Exception):
            raise next_item
        return next_item


class _FakeClient:
    def __init__(self, responses):
        self.chat = SimpleNamespace(completions=_FakeCompletions(responses))


def _tool_call(call_id: str, name: str, arguments: str = "{}"):
    return SimpleNamespace(
        id=call_id,
        type="function",
        function=SimpleNamespace(name=name, arguments=arguments),
    )


def _completion(content: str = "", tool_calls=None):
    msg = SimpleNamespace(content=content, tool_calls=tool_calls or [])
    return SimpleNamespace(choices=[SimpleNamespace(message=msg)])


def test_agent_executes_tool_and_returns_response():
    mock = MockSerialPort(initial_temp_c=27.5, telemetry_interval_seconds=0.05)
    sm = StateManager()
    bt = BluetoothService(
        sm,
        port="MOCK",
        ack_timeout=0.4,
        auto_reconnect=False,
        mock_mode=True,
        serial_factory=lambda _p, _b, _t: mock,
    )
    bt.connect()
    time.sleep(0.08)
    try:
        tools = BellaTools(bt, command_timeout=0.4)
        fake_client = _FakeClient(
            [
                _completion(tool_calls=[_tool_call("call_1", "turn_on_lamp", "{}")]),
                _completion(content="Sure! I've turned on the lamp."),
            ]
        )
        agent = BellaAgent(_make_config(), tools, client=fake_client)
        reply = agent.run_turn("Bella, it's getting dark. Turn on the light.")
        assert reply.error is None
        assert reply.text == "Sure! I've turned on the lamp."
        assert len(reply.tool_executions) == 1
        assert reply.tool_executions[0].name == "turn_on_lamp"
        assert reply.tool_executions[0].result["ok"] is True
        assert sm.snapshot().lamp_on is True
    finally:
        bt.disconnect()


def test_agent_missing_api_key_handled_cleanly():
    sm = StateManager()
    bt = BluetoothService(sm, mock_mode=True)
    tools = BellaTools(bt)
    agent = BellaAgent(_make_config(api_key=""), tools)
    reply = agent.run_turn("Hello Bella")
    assert reply.error is not None
    assert "OPENROUTER_API_KEY" in reply.text


def test_agent_sanitizes_api_key_from_openrouter_errors():
    sm = StateManager()
    bt = BluetoothService(sm, mock_mode=True)
    tools = BellaTools(bt)
    secret = "sk-or-v1-supersecret"
    fake_client = _FakeClient([RuntimeError(f"Auth error with key {secret}")])
    agent = BellaAgent(_make_config(api_key=secret), tools, client=fake_client)
    reply = agent.run_turn("Hello Bella")
    assert reply.error is not None
    assert secret not in reply.error
    assert secret not in reply.text
