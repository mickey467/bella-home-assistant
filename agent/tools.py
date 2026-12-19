"""Validated hardware tools exposed to the Bella OpenRouter agent."""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Callable

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from hardware.protocol import MAX_TEMP_LIMIT_C, MIN_TEMP_LIMIT_C
from services.bluetooth_service import BluetoothService


class NoArgsInput(BaseModel):
    """Schema for tools that accept no arguments."""

    model_config = ConfigDict(extra="forbid")


class SetTemperatureLimitInput(BaseModel):
    """Validated input schema for setting the TM4C123 temperature threshold."""

    model_config = ConfigDict(extra="forbid")

    limit_celsius: int = Field(
        ...,
        ge=MIN_TEMP_LIMIT_C,
        le=MAX_TEMP_LIMIT_C,
        description=(
            f"Integer temperature threshold in degrees Celsius "
            f"({MIN_TEMP_LIMIT_C} to {MAX_TEMP_LIMIT_C})."
        ),
    )

    @field_validator("limit_celsius", mode="before")
    @classmethod
    def _reject_bool_and_non_int(cls, value: Any) -> int:
        if isinstance(value, bool):
            raise ValueError("limit_celsius must be an integer, not a boolean.")
        if isinstance(value, float) and not value.is_integer():
            raise ValueError("limit_celsius must be a whole integer in degrees Celsius.")
        if isinstance(value, str):
            stripped = value.strip()
            if not stripped or not (
                stripped.isdigit() or (stripped.startswith("-") and stripped[1:].isdigit())
            ):
                raise ValueError("limit_celsius must be a valid integer.")
            return int(stripped)
        if isinstance(value, (int, float)):
            return int(value)
        raise ValueError("limit_celsius must be an integer.")


@dataclass(frozen=True)
class ToolDefinition:
    """Metadata, schema, and handler for one Bella tool."""

    name: str
    description: str
    input_model: type[BaseModel]
    handler: Callable[[BaseModel], dict[str, Any]]

    def to_openai_schema(self) -> dict[str, Any]:
        """Convert to OpenAI/OpenRouter tool definition schema."""
        schema = self.input_model.model_json_schema()
        schema.pop("title", None)
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": schema,
            },
        }


class BellaTools:
    """Provides the 11 approved hardware tools backed by BluetoothService."""

    def __init__(
        self,
        bluetooth: BluetoothService,
        *,
        command_timeout: float = 3.0,
    ) -> None:
        self._bluetooth = bluetooth
        self._command_timeout = float(command_timeout)
        self._definitions = self._build_definitions()

    @property
    def definitions(self) -> dict[str, ToolDefinition]:
        return self._definitions

    def openai_tools(self) -> list[dict[str, Any]]:
        """Return OpenAI/OpenRouter tool schemas for all 11 tools."""
        return [tool.to_openai_schema() for tool in self._definitions.values()]

    def execute(self, name: str, raw_arguments: dict[str, Any] | str | None) -> dict[str, Any]:
        """Validate arguments against schema and invoke the named tool safely."""
        tool = self._definitions.get(name)
        if tool is None:
            return {
                "ok": False,
                "error": f"Unknown or disallowed tool: {name}",
            }

        if raw_arguments is None:
            parsed_args: dict[str, Any] = {}
        elif isinstance(raw_arguments, str):
            stripped = raw_arguments.strip()
            if not stripped:
                parsed_args = {}
            else:
                try:
                    loaded = json.loads(stripped)
                except json.JSONDecodeError as exc:
                    return {
                        "ok": False,
                        "error": f"Invalid JSON arguments for {name}: {exc.msg}",
                    }
                if not isinstance(loaded, dict):
                    return {
                        "ok": False,
                        "error": f"Arguments for {name} must be a JSON object.",
                    }
                parsed_args = loaded
        elif isinstance(raw_arguments, dict):
            parsed_args = raw_arguments
        else:
            return {
                "ok": False,
                "error": f"Invalid argument container for {name}.",
            }

        try:
            validated = tool.input_model.model_validate(parsed_args)
        except ValidationError as exc:
            return {
                "ok": False,
                "error": f"Argument validation failed for {name}: {exc.errors()}",
            }

        try:
            return tool.handler(validated)
        except Exception as exc:
            return {
                "ok": False,
                "connected": self._bluetooth.is_connected,
                "error": f"Tool {name} failed unexpectedly: {exc}",
            }

    def _disconnected_payload(self, action: str) -> dict[str, Any]:
        return {
            "ok": False,
            "connected": False,
            "action": action,
            "error": "Hardware communication is unavailable because the HC-05 Bluetooth link is disconnected.",
        }

    def _turn_on_lamp(self, _: BaseModel) -> dict[str, Any]:
        res = self._bluetooth.send_lamp(True, timeout=self._command_timeout)
        return {
            "ok": res.ok,
            "connected": res.connected,
            "confirmed": res.confirmed,
            "timed_out": res.timed_out,
            "device": "lamp",
            "state": "on" if res.ok else "unknown",
            "message": res.message,
        }

    def _turn_off_lamp(self, _: BaseModel) -> dict[str, Any]:
        res = self._bluetooth.send_lamp(False, timeout=self._command_timeout)
        return {
            "ok": res.ok,
            "connected": res.connected,
            "confirmed": res.confirmed,
            "timed_out": res.timed_out,
            "device": "lamp",
            "state": "off" if res.ok else "unknown",
            "message": res.message,
        }

    def _get_lamp_status(self, _: BaseModel) -> dict[str, Any]:
        if not self._bluetooth.is_connected:
            return self._disconnected_payload("get_lamp_status")
        snap = self._bluetooth.state_manager.snapshot()
        if snap.lamp_on is None:
            _, snap = self._bluetooth.request_status(settle_seconds=0.25)
        state = "unknown" if snap.lamp_on is None else ("on" if snap.lamp_on else "off")
        return {
            "ok": snap.lamp_on is not None,
            "connected": snap.connected,
            "device": "lamp",
            "state": state,
            "confirmed": snap.lamp_on is not None,
            "message": (
                f"Lamp state is {state}."
                if snap.lamp_on is not None
                else "Lamp state has not been confirmed by the microcontroller yet."
            ),
        }

    def _turn_on_plug(self, _: BaseModel) -> dict[str, Any]:
        res = self._bluetooth.send_plug(True, timeout=self._command_timeout)
        return {
            "ok": res.ok,
            "connected": res.connected,
            "confirmed": res.confirmed,
            "timed_out": res.timed_out,
            "device": "power_plug",
            "state": "on" if res.ok else "unknown",
            "message": res.message,
        }

    def _turn_off_plug(self, _: BaseModel) -> dict[str, Any]:
        res = self._bluetooth.send_plug(False, timeout=self._command_timeout)
        return {
            "ok": res.ok,
            "connected": res.connected,
            "confirmed": res.confirmed,
            "timed_out": res.timed_out,
            "device": "power_plug",
            "state": "off" if res.ok else "unknown",
            "message": res.message,
        }

    def _get_plug_status(self, _: BaseModel) -> dict[str, Any]:
        if not self._bluetooth.is_connected:
            return self._disconnected_payload("get_plug_status")
        snap = self._bluetooth.state_manager.snapshot()
        if snap.plug_on is None:
            _, snap = self._bluetooth.request_status(settle_seconds=0.25)
        state = "unknown" if snap.plug_on is None else ("on" if snap.plug_on else "off")
        return {
            "ok": snap.plug_on is not None,
            "connected": snap.connected,
            "device": "power_plug",
            "state": state,
            "confirmed": snap.plug_on is not None,
            "message": (
                f"Power plug state is {state}."
                if snap.plug_on is not None
                else "Power plug state has not been confirmed by the microcontroller yet."
            ),
        }

    def _get_temperature(self, _: BaseModel) -> dict[str, Any]:
        if not self._bluetooth.is_connected:
            return self._disconnected_payload("get_temperature")
        snap = self._bluetooth.state_manager.snapshot()
        if snap.temperature_c is None or snap.temperature_stale:
            _, snap = self._bluetooth.request_status(settle_seconds=0.25)
        if snap.temperature_c is None:
            return {
                "ok": False,
                "connected": snap.connected,
                "temperature_c": None,
                "stale": True,
                "alarm_active": snap.alarm_active,
                "message": "No valid LM35 temperature reading has been received yet.",
            }
        if snap.temperature_stale:
            return {
                "ok": False,
                "connected": snap.connected,
                "temperature_c": snap.temperature_c,
                "stale": True,
                "age_seconds": (
                    round(snap.temperature_age_seconds, 1)
                    if snap.temperature_age_seconds is not None
                    else None
                ),
                "alarm_active": snap.alarm_active,
                "message": "Latest temperature reading is stale; live reading could not be refreshed.",
            }
        return {
            "ok": True,
            "connected": snap.connected,
            "temperature_c": snap.temperature_c,
            "stale": False,
            "age_seconds": (
                round(snap.temperature_age_seconds, 2)
                if snap.temperature_age_seconds is not None
                else 0.0
            ),
            "alarm_active": snap.alarm_active,
            "temperature_limit_c": snap.temperature_limit_c,
            "message": f"Current room temperature is {snap.temperature_c:.1f} degrees Celsius.",
        }

    def _get_door_status(self, _: BaseModel) -> dict[str, Any]:
        if not self._bluetooth.is_connected:
            return self._disconnected_payload("get_door_status")
        snap = self._bluetooth.state_manager.snapshot()
        if snap.door_open is None:
            _, snap = self._bluetooth.request_status(settle_seconds=0.25)
        if snap.door_open is None:
            return {
                "ok": False,
                "connected": snap.connected,
                "door": "unknown",
                "message": "Door state has not been reported by the microcontroller yet.",
            }
        door_str = "open" if snap.door_open else "closed"
        return {
            "ok": True,
            "connected": snap.connected,
            "door": door_str,
            "message": f"The door is currently {door_str}.",
        }

    def _set_temperature_limit(self, args: BaseModel) -> dict[str, Any]:
        assert isinstance(args, SetTemperatureLimitInput)
        res = self._bluetooth.send_temperature_limit(args.limit_celsius)
        return {
            "ok": res.ok,
            "connected": res.connected,
            "limit_celsius": args.limit_celsius,
            "ack_supported": False,
            "message": res.message,
        }

    def _get_home_status(self, _: BaseModel) -> dict[str, Any]:
        if not self._bluetooth.is_connected:
            return self._disconnected_payload("get_home_status")
        _, snap = self._bluetooth.request_status(settle_seconds=0.25)
        lamp_str = "unknown" if snap.lamp_on is None else ("on" if snap.lamp_on else "off")
        plug_str = "unknown" if snap.plug_on is None else ("on" if snap.plug_on else "off")
        door_str = (
            "unknown" if snap.door_open is None else ("open" if snap.door_open else "closed")
        )
        alarm_str = (
            "unknown"
            if snap.alarm_active is None
            else ("active" if snap.alarm_active else "inactive")
        )
        return {
            "ok": snap.connected,
            "connected": snap.connected,
            "lamp": lamp_str,
            "power_plug": plug_str,
            "temperature_c": snap.temperature_c,
            "temperature_stale": snap.temperature_stale,
            "door": door_str,
            "alarm": alarm_str,
            "temperature_limit_c": snap.temperature_limit_c,
        }

    def _turn_off_everything(self, _: BaseModel) -> dict[str, Any]:
        if not self._bluetooth.is_connected:
            return self._disconnected_payload("turn_off_everything")
        lamp_res = self._bluetooth.send_lamp(False, timeout=self._command_timeout)
        plug_res = self._bluetooth.send_plug(False, timeout=self._command_timeout)
        all_ok = lamp_res.ok and plug_res.ok
        return {
            "ok": all_ok,
            "connected": lamp_res.connected and plug_res.connected,
            "lamp": {
                "ok": lamp_res.ok,
                "confirmed": lamp_res.confirmed,
                "state": "off" if lamp_res.ok else "unknown",
                "message": lamp_res.message,
            },
            "power_plug": {
                "ok": plug_res.ok,
                "confirmed": plug_res.confirmed,
                "state": "off" if plug_res.ok else "unknown",
                "message": plug_res.message,
            },
        }

    def _build_definitions(self) -> dict[str, ToolDefinition]:
        items = [
            ToolDefinition(
                name="turn_on_lamp",
                description="Turn the physical lamp ON via the TM4C123 relay and wait for ACK confirmation.",
                input_model=NoArgsInput,
                handler=self._turn_on_lamp,
            ),
            ToolDefinition(
                name="turn_off_lamp",
                description="Turn the physical lamp OFF via the TM4C123 relay and wait for ACK confirmation.",
                input_model=NoArgsInput,
                handler=self._turn_off_lamp,
            ),
            ToolDefinition(
                name="get_lamp_status",
                description="Retrieve the latest confirmed lamp state (on, off, or unknown).",
                input_model=NoArgsInput,
                handler=self._get_lamp_status,
            ),
            ToolDefinition(
                name="turn_on_plug",
                description="Turn the physical power plug ON via the TM4C123 relay and wait for ACK confirmation.",
                input_model=NoArgsInput,
                handler=self._turn_on_plug,
            ),
            ToolDefinition(
                name="turn_off_plug",
                description="Turn the physical power plug OFF via the TM4C123 relay and wait for ACK confirmation.",
                input_model=NoArgsInput,
                handler=self._turn_off_plug,
            ),
            ToolDefinition(
                name="get_plug_status",
                description="Retrieve the latest confirmed power plug state (on, off, or unknown).",
                input_model=NoArgsInput,
                handler=self._get_plug_status,
            ),
            ToolDefinition(
                name="get_temperature",
                description="Retrieve the latest valid LM35 room temperature reading in degrees Celsius.",
                input_model=NoArgsInput,
                handler=self._get_temperature,
            ),
            ToolDefinition(
                name="get_door_status",
                description="Retrieve the latest valid magnetic door switch status (open, closed, or unknown).",
                input_model=NoArgsInput,
                handler=self._get_door_status,
            ),
            ToolDefinition(
                name="set_temperature_limit",
                description="Set the temperature alarm threshold in degrees Celsius on the microcontroller.",
                input_model=SetTemperatureLimitInput,
                handler=self._set_temperature_limit,
            ),
            ToolDefinition(
                name="get_home_status",
                description="Collect the latest available home status across lamp, plug, temperature, door, and alarm.",
                input_model=NoArgsInput,
                handler=self._get_home_status,
            ),
            ToolDefinition(
                name="turn_off_everything",
                description="Turn off both the lamp and the power plug sequentially and report each confirmation.",
                input_model=NoArgsInput,
                handler=self._turn_off_everything,
            ),
        ]
        return {item.name: item for item in items}
