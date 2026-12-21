"""OpenAI adapter for one strict JSON-schema event-brief response."""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any

from openai import OpenAI

from catering_agent.constants import LLM_REQUEST_TIMEOUT_S, LLM_TEMPERATURE_EXTRACTION
from catering_agent.llm.providers.base import LLMProviderError
from catering_agent.llm.providers.telemetry import llm_call, sdk_usage


class OpenAIBriefExtractionProvider:
    """Use strict Structured Outputs and return only the parsed JSON object."""

    provider_name = "openai"

    def __init__(
        self, api_key: str, model_id: str, *, client: Any | None = None
    ) -> None:
        self.model_id = model_id
        self._client: Any = client or OpenAI(
            api_key=api_key, timeout=LLM_REQUEST_TIMEOUT_S
        )

    def extract(
        self,
        *,
        system_prompt: str,
        user_brief: str,
        output_schema: Mapping[str, object],
    ) -> Mapping[str, object]:
        return self._structured_call(
            "event-brief", "event_brief", system_prompt, user_brief, output_schema
        )

    def select_menu(
        self,
        *,
        system_prompt: str,
        selection_input: str,
        output_schema: Mapping[str, object],
    ) -> Mapping[str, object]:
        return self._structured_call(
            "menu-selection",
            "menu_selection",
            system_prompt,
            selection_input,
            output_schema,
        )

    def _structured_call(
        self,
        request_name: str,
        schema_name: str,
        system_prompt: str,
        user_content: str,
        output_schema: Mapping[str, object],
    ) -> Mapping[str, object]:
        with llm_call(self.provider_name, self.model_id, request_name) as call:
            response = self._client.responses.create(
                model=self.model_id,
                temperature=LLM_TEMPERATURE_EXTRACTION,
                store=False,
                input=[
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_content},
                ],
                text={
                    "format": {
                        "type": "json_schema",
                        "name": schema_name,
                        "strict": True,
                        "schema": dict(output_schema),
                    }
                },
            )
            call.update(sdk_usage(response))
            return _structured_output(response, request_name)


def _structured_output(response: Any, request_name: str) -> Mapping[str, object]:
    try:
        parsed = json.loads(response.output_text)
    except (AttributeError, TypeError, json.JSONDecodeError) as error:
        raise LLMProviderError(
            f"OpenAI did not return a complete structured {request_name}"
        ) from error
    if not isinstance(parsed, Mapping):
        raise LLMProviderError(f"OpenAI {request_name} output must be an object")
    return parsed
