"""Anthropic adapter for one forced structured tool call per request."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from anthropic import Anthropic

from catering_agent.constants import LLM_REQUEST_TIMEOUT_S, LLM_TEMPERATURE_EXTRACTION
from catering_agent.llm.providers.base import LLMProviderError
from catering_agent.llm.providers.telemetry import llm_call, sdk_usage


class AnthropicBriefExtractionProvider:
    """Use one forced client tool call and return only its validated input."""

    provider_name = "anthropic"

    def __init__(
        self, api_key: str, model_id: str, *, client: Any | None = None
    ) -> None:
        self.model_id = model_id
        self._client: Any = client or Anthropic(
            api_key=api_key, timeout=LLM_REQUEST_TIMEOUT_S
        )

    def extract(
        self,
        *,
        system_prompt: str,
        user_brief: str,
        output_schema: Mapping[str, object],
    ) -> Mapping[str, object]:
        return self._forced_tool_call(
            request_name="event-brief",
            tool_name="submit_event_brief",
            description="Submit only the structured event brief extraction.",
            system_prompt=system_prompt,
            user_content=user_brief,
            output_schema=output_schema,
        )

    def select_menu(
        self,
        *,
        system_prompt: str,
        selection_input: str,
        output_schema: Mapping[str, object],
    ) -> Mapping[str, object]:
        return self._forced_tool_call(
            request_name="menu-selection",
            tool_name="submit_menu_selection",
            description="Submit only one supplied menu ID.",
            system_prompt=system_prompt,
            user_content=selection_input,
            output_schema=output_schema,
        )

    def _forced_tool_call(
        self,
        *,
        request_name: str,
        tool_name: str,
        description: str,
        system_prompt: str,
        user_content: str,
        output_schema: Mapping[str, object],
    ) -> Mapping[str, object]:
        with llm_call(self.provider_name, self.model_id, request_name) as call:
            response = self._client.messages.create(
                model=self.model_id,
                max_tokens=1024,
                temperature=LLM_TEMPERATURE_EXTRACTION,
                system=system_prompt,
                messages=[{"role": "user", "content": user_content}],
                tools=[
                    {
                        "name": tool_name,
                        "description": description,
                        "strict": True,
                        "input_schema": dict(output_schema),
                    }
                ],
                tool_choice={
                    "type": "tool",
                    "name": tool_name,
                    "disable_parallel_tool_use": True,
                },
            )
            call.update(sdk_usage(response))
            for block in response.content:
                tool_input = getattr(block, "input", None)
                if (
                    getattr(block, "type", None) == "tool_use"
                    and getattr(block, "name", None) == tool_name
                    and isinstance(tool_input, Mapping)
                ):
                    return tool_input
            raise LLMProviderError(
                f"Anthropic did not return the {request_name} tool input"
            )
