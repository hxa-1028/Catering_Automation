"""Ollama adapter for local JSON-schema constrained LLM responses."""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from catering_agent.constants import (
    LLM_TEMPERATURE_EXTRACTION,
    OLLAMA_REQUEST_TIMEOUT_S,
)
from catering_agent.llm.providers.base import LLMProviderError
from catering_agent.llm.providers.telemetry import llm_call

_OLLAMA_CHAT_URL = "http://ollama:11434/api/chat"


class OllamaBriefExtractionProvider:
    """Use Ollama's local schema-output API without an API key."""

    provider_name = "ollama"

    def __init__(
        self,
        model_id: str,
        *,
        chat_url: str = _OLLAMA_CHAT_URL,
        opener: Any | None = None,
    ) -> None:
        self.model_id = model_id
        self._chat_url = chat_url
        self._opener: Any = opener or urlopen

    def extract(
        self,
        *,
        system_prompt: str,
        user_brief: str,
        output_schema: Mapping[str, object],
    ) -> Mapping[str, object]:
        return self._chat(
            request_name="event-brief",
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
        return self._chat(
            request_name="menu-selection",
            system_prompt=system_prompt,
            user_content=selection_input,
            output_schema=output_schema,
        )

    def _chat(
        self,
        *,
        request_name: str,
        system_prompt: str,
        user_content: str,
        output_schema: Mapping[str, object],
    ) -> Mapping[str, object]:
        schema = dict(output_schema)
        payload = {
            "model": self.model_id,
            "stream": False,
            "think": False,
            "format": schema,
            "options": {"temperature": LLM_TEMPERATURE_EXTRACTION},
            "messages": [
                {
                    "role": "system",
                    "content": _schema_constrained_prompt(system_prompt, schema),
                },
                {"role": "user", "content": user_content},
            ],
        }
        request = Request(
            self._chat_url,
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with llm_call(self.provider_name, self.model_id, request_name) as call:
            response_payload = self._post(request, request_name)
            if isinstance(response_payload, Mapping):
                call.update(
                    input_tokens=_int_or_none(
                        response_payload.get("prompt_eval_count")
                    ),
                    output_tokens=_int_or_none(response_payload.get("eval_count")),
                )
            return _parsed_content(response_payload, request_name)

    def _post(self, request: Request, request_name: str) -> object:
        try:
            with self._opener(request, timeout=OLLAMA_REQUEST_TIMEOUT_S) as response:
                return json.loads(response.read().decode("utf-8"))
        except (
            HTTPError,
            OSError,
            URLError,
            UnicodeDecodeError,
            json.JSONDecodeError,
        ) as error:
            raise LLMProviderError(
                f"Ollama did not return a complete structured {request_name}"
            ) from error


def _int_or_none(value: object) -> int | None:
    return value if isinstance(value, int) else None


def _parsed_content(
    response_payload: object, request_name: str
) -> Mapping[str, object]:
    """Return the schema-constrained JSON object from an Ollama chat response."""

    if not isinstance(response_payload, Mapping):
        raise LLMProviderError(f"Ollama {request_name} response must be an object")
    message = response_payload.get("message")
    if not isinstance(message, Mapping):
        raise LLMProviderError(f"Ollama {request_name} response has no message")
    content = message.get("content")
    if not isinstance(content, str):
        raise LLMProviderError(f"Ollama {request_name} response has no JSON content")
    try:
        parsed = json.loads(content)
    except json.JSONDecodeError as error:
        raise LLMProviderError(
            f"Ollama did not return valid structured {request_name} JSON"
        ) from error
    if not isinstance(parsed, Mapping):
        raise LLMProviderError(f"Ollama {request_name} output must be an object")
    return parsed


def _schema_constrained_prompt(
    system_prompt: str, output_schema: Mapping[str, object]
) -> str:
    """Ground local models with the same schema the runtime enforces."""

    return (
        f"{system_prompt}\n\n<output_schema>\n"
        f"{json.dumps(output_schema, ensure_ascii=False, sort_keys=True)}\n"
        "</output_schema>\nReturn only a JSON object that satisfies this schema."
    )
