"""OpenRouter tool-calling agent for Bella."""

from __future__ import annotations

import json
import logging
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Any, Optional

from openai import OpenAI

from agent.prompts import BELLA_SYSTEM_PROMPT
from agent.tools import BellaTools
from config import BellaConfig

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ToolExecutionRecord:
    """Record of one tool invocation during an agent turn."""

    name: str
    arguments: str
    result: dict[str, Any]


@dataclass(frozen=True)
class AgentResponse:
    """Final output produced by BellaAgent for one user message."""

    text: str
    tool_executions: list[ToolExecutionRecord] = field(default_factory=list)
    error: Optional[str] = None


def verify_model_tool_support(
    model_id: str,
    base_url: str = "https://openrouter.ai/api/v1",
    timeout: float = 10.0,
) -> tuple[bool, str]:
    """Query OpenRouter's public models endpoint to verify `tools` parameter support."""
    url = f"{base_url.rstrip('/')}/models?supported_parameters=tools"
    req = urllib.request.Request(url, headers={"Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
        return False, f"Could not verify OpenRouter model tool support: {exc}"

    models = payload.get("data", [])
    ids = {item.get("id") for item in models if isinstance(item, dict)}
    if model_id in ids:
        return True, f"Model '{model_id}' supports tool calling on OpenRouter."
    return (
        False,
        f"Model '{model_id}' was not listed under OpenRouter models supporting 'tools'.",
    )


class BellaAgent:
    """Coordinates OpenRouter tool calling with sequential hardware tool execution."""

    def __init__(
        self,
        config: BellaConfig,
        tools: BellaTools,
        *,
        client: Optional[Any] = None,
        max_tool_rounds: int = 6,
        max_history_messages: int = 20,
    ) -> None:
        self._config = config
        self._tools = tools
        self._client = client
        self._max_tool_rounds = max(1, int(max_tool_rounds))
        self._max_history_messages = max(4, int(max_history_messages))
        self._history: list[dict[str, Any]] = []

    def reset_history(self) -> None:
        """Clear prior conversation turns."""
        self._history.clear()

    def _get_client(self) -> Any:
        if self._client is not None:
            return self._client
        if not self._config.openrouter_api_key:
            raise ValueError(
                "OPENROUTER_API_KEY is not set. Add it to your .env file before running Bella."
            )
        self._client = OpenAI(
            base_url=self._config.openrouter_base_url,
            api_key=self._config.openrouter_api_key,
            timeout=self._config.openrouter_timeout_seconds,
            default_headers={
                "HTTP-Referer": self._config.openrouter_site_url,
                "X-Title": self._config.openrouter_app_name,
            },
        )
        return self._client

    def _sanitize_error(self, exc: Exception) -> str:
        msg = str(exc)
        key = self._config.openrouter_api_key
        if key:
            msg = msg.replace(key, "***")
        return msg

    def _trim_history(self) -> None:
        if len(self._history) <= self._max_history_messages:
            return
        # Keep the most recent turns starting cleanly from a user message.
        sliced = self._history[-self._max_history_messages :]
        for idx, msg in enumerate(sliced):
            if msg.get("role") == "user":
                self._history = sliced[idx:]
                return
        self._history = sliced

    @staticmethod
    def _serialize_assistant_message(message: Any) -> dict[str, Any]:
        entry: dict[str, Any] = {
            "role": "assistant",
            "content": getattr(message, "content", None) or "",
        }
        tool_calls = getattr(message, "tool_calls", None)
        if tool_calls:
            serialized_calls = []
            for tc in tool_calls:
                serialized_calls.append(
                    {
                        "id": tc.id,
                        "type": "function",
                        "function": {
                            "name": tc.function.name,
                            "arguments": tc.function.arguments or "{}",
                        },
                    }
                )
            entry["tool_calls"] = serialized_calls
        return entry

    def run_turn(self, user_text: str) -> AgentResponse:
        """Process one user message through OpenRouter and invoke tools sequentially."""
        cleaned = user_text.strip()
        if not cleaned:
            return AgentResponse(text="I did not catch anything. Could you please repeat that?")

        try:
            client = self._get_client()
        except ValueError as exc:
            return AgentResponse(text=str(exc), error=str(exc))

        working_messages: list[dict[str, Any]] = [
            {"role": "system", "content": BELLA_SYSTEM_PROMPT},
            *self._history,
            {"role": "user", "content": cleaned},
        ]
        turn_messages: list[dict[str, Any]] = [{"role": "user", "content": cleaned}]
        executions: list[ToolExecutionRecord] = []
        openai_tools = self._tools.openai_tools()

        for _round in range(self._max_tool_rounds):
            try:
                completion = client.chat.completions.create(
                    model=self._config.openrouter_model,
                    messages=working_messages,
                    tools=openai_tools,
                    tool_choice="auto",
                )
            except Exception as exc:
                safe_err = self._sanitize_error(exc)
                logger.warning("OpenRouter request failed: %s", safe_err)
                reply = (
                    "I am having trouble reaching the AI service right now. "
                    "Please check your OpenRouter API key, model name, or internet connection."
                )
                return AgentResponse(
                    text=reply,
                    tool_executions=executions,
                    error=safe_err,
                )

            choices = getattr(completion, "choices", None) or []
            if not choices:
                reply = "I received an empty response from the AI service."
                return AgentResponse(
                    text=reply,
                    tool_executions=executions,
                    error="Empty choices from OpenRouter.",
                )

            assistant_msg = choices[0].message
            serialized_assistant = self._serialize_assistant_message(assistant_msg)
            working_messages.append(serialized_assistant)
            turn_messages.append(serialized_assistant)

            tool_calls = getattr(assistant_msg, "tool_calls", None) or []
            if not tool_calls:
                final_text = (getattr(assistant_msg, "content", None) or "").strip()
                if not final_text:
                    final_text = "Done."
                self._history.extend(turn_messages)
                self._trim_history()
                return AgentResponse(text=final_text, tool_executions=executions)

            # Execute tool calls strictly sequentially so hardware commands never overlap.
            for tc in tool_calls:
                fn_name = tc.function.name
                raw_args = tc.function.arguments or "{}"
                result = self._tools.execute(fn_name, raw_args)
                executions.append(
                    ToolExecutionRecord(name=fn_name, arguments=raw_args, result=result)
                )
                tool_msg = {
                    "role": "tool",
                    "tool_call_id": tc.id,
                    "name": fn_name,
                    "content": json.dumps(result),
                }
                working_messages.append(tool_msg)
                turn_messages.append(tool_msg)

        fallback = (
            "I reached the maximum number of tool steps without a final answer. "
            "Please try rephrasing your request."
        )
        return AgentResponse(
            text=fallback,
            tool_executions=executions,
            error="Exceeded max_tool_rounds",
        )
