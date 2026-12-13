"""OpenAI-compatible provider adapter (non-streaming chat completions).

Small generic adapter for self-hosted / HuggingFace UI-TARS style
endpoints: ``POST {base_url}/chat/completions`` with ``stream: False``.
Multimodal ``LLMMessage`` payloads (incl. PNG data URLs) and optional
``temperature`` are forwarded;
standard OpenAI function schemas are sent when *tools* are given but
manually configured models are catalogued with ``supports_tools=False``.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncGenerator, Collection
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import httpx
from typing_extensions import override

from . import _streaming, _transport
from ._openai_chat import (
    OpenAIChatHttpAdapter,
    apply_generation_options,
    lower_message,
    map_finish_reason,
    map_usage,
    tools_payload,
)
from ._streaming import StreamContext
from ._transport import ErrorResponse
from .base import (
    ChatOptions,
    Delta,
    LLMMessage,
    ProviderResponseError,
    ProviderTimeoutError,
    ToolSchema,
)
from .egress import MAX_RESPONSE_BYTES, read_limited, validate_provider_base_url

if TYPE_CHECKING:
    from .egress import AsyncHttpClient

CHAT_COMPLETIONS_PATH = "/chat/completions"
LABEL = "OpenAI-compatible"


def validate_base_url(base_url: str, *, private_hosts: Collection[str] = ()) -> str:
    """Validate an http/https base URL; return it without trailing slash.

    Shared by the adapter constructor and the service layer (see
    :func:`~.egress.validate_provider_base_url`). Raises ``ValueError``.
    """
    return validate_provider_base_url(base_url, private_hosts=private_hosts)


@dataclass(frozen=True)
class _Reply:
    """A bounded completion body, or the error response instead."""

    status: int
    body: bytes
    error: ErrorResponse | None


class OpenAICompatibleAdapter(OpenAIChatHttpAdapter):
    """Generic OpenAI-compatible chat-completions adapter (no streaming)."""

    name = "openai-compatible"
    label = LABEL

    def __init__(
        self,
        base_url: str,
        api_key: str = "",
        client: AsyncHttpClient | None = None,
        private_hosts: Collection[str] = (),
    ) -> None:
        """Create an adapter for *base_url*; an empty *api_key* sends no auth."""
        cleaned = (base_url or "").strip()
        if not cleaned:
            raise ValueError("base_url must not be empty")
        super().__init__(cleaned, private_hosts=private_hosts, client=client)
        self._api_key = api_key or ""

    @override
    def _build_payload(
        self,
        model: str,
        messages: list[LLMMessage],
        tools: list[ToolSchema],
        opts: ChatOptions,
    ) -> dict[str, Any]:
        """Build the non-streaming chat-completions payload."""
        payload: dict[str, Any] = {
            "model": model,
            "messages": [lower_message(message) for message in messages],
            "stream": False,
        }
        if tools:
            payload["tools"] = tools_payload(tools)
        apply_generation_options(payload, opts)
        return payload

    @override
    async def _send(
        self, payload: dict[str, Any], context: StreamContext
    ) -> AsyncGenerator[Delta, None]:
        """POST one non-streaming completion; yield it as a single delta.

        Raises:
            ProviderAuthError: On HTTP 401/403.
            ProviderRateLimitError: On HTTP 429.
            ProviderTimeoutError: On network/total-request timeouts.
            ProviderResponseError: On other HTTP errors or malformed bodies.
        """
        timeout = _streaming.httpx_stream_timeout(context.options)
        async with self._connect(timeout) as client:
            reply = await self._fetch_within_deadline(client, payload, context)
            if reply.error is not None:
                raise _transport.status_error(
                    reply.error, provider=self.name, label=LABEL
                )
            expired = context.total_timeout_error()
            if expired is not None:
                raise expired
            yield self._parse_response(reply.status, reply.body)

    async def _fetch_within_deadline(
        self, client: AsyncHttpClient, payload: dict[str, Any], context: StreamContext
    ) -> _Reply:
        """Fetch the whole response within min(header, remaining total) time.

        Like the streaming adapters combine phase and deadline (see
        :func:`~._streaming.effective_timeout`).
        """
        effective = context.header_timeout()
        try:
            if effective is None:
                return await self._fetch(client, payload, context)
            return await asyncio.wait_for(
                self._fetch(client, payload, context), timeout=effective
            )
        except TimeoutError as exc:
            raise context.header_or_total_timeout(
                _streaming.positive_timeout(context.options.header_timeout_seconds)
            ) from exc
        except httpx.TimeoutException as exc:
            raise ProviderTimeoutError(
                f"{LABEL} request timed out", provider=self.name
            ) from exc
        except httpx.HTTPError as exc:
            raise _transport.map_httpx_error(
                exc, provider=self.name, label=LABEL
            ) from exc

    async def _fetch(
        self, client: AsyncHttpClient, payload: dict[str, Any], context: StreamContext
    ) -> _Reply:
        """Return a bounded body, or the error response instead."""
        headers = {"Content-Type": "application/json"}
        if self._api_key:
            headers["Authorization"] = f"Bearer {self._api_key}"
        async with client.stream(
            "POST",
            f"{self._base_url}{CHAT_COMPLETIONS_PATH}",
            json=payload,
            headers=headers,
            timeout=_streaming.httpx_stream_timeout(context.options),
        ) as response:
            status = response.status_code
            if status >= 400:
                error = await _transport.read_error_response(response)
                return _Reply(status, b"", error)
            body = await read_limited(
                response, MAX_RESPONSE_BYTES, provider=self.name, label=LABEL
            )
            return _Reply(status, body, None)

    def _parse_response(self, status_code: int, raw: bytes) -> Delta:
        """Parse a non-streaming chat-completions body into one delta."""
        try:
            body = json.loads(raw)
        except ValueError as exc:
            raise ProviderResponseError(
                f"{LABEL} response was not JSON",
                provider=self.name,
                status_code=status_code,
            ) from exc
        if not isinstance(body, dict):
            raise ProviderResponseError(
                f"{LABEL} response was not an object",
                provider=self.name,
                status_code=status_code,
            )
        error_payload = body.get("error")
        if isinstance(error_payload, dict):
            message = str(error_payload.get("message", "") or "request failed")
            raise ProviderResponseError(
                f"{LABEL} error: {message}",
                provider=self.name,
                status_code=status_code,
                response_body=message[: _transport.RESPONSE_BODY_MAX_CHARS],
            )
        text, finish_reason, tool_calls = _first_choice(body.get("choices", []))
        usage = map_usage(body.get("usage"))
        if not text and not tool_calls and usage is None and finish_reason is None:
            raise ProviderResponseError(
                f"{LABEL} response had no choices or usage",
                provider=self.name,
                status_code=status_code,
            )
        return Delta(
            text=text,
            tool_calls=tuple(tool_calls),
            usage=usage,
            finish_reason=finish_reason,
        )


def _first_choice(choices: object) -> tuple[str, str | None, list[dict[str, Any]]]:
    """Return text, finish reason and tool calls of the first choice."""
    if not isinstance(choices, list) or not choices:
        return "", None, []
    choice = choices[0] if isinstance(choices[0], dict) else {}
    finish_reason = map_finish_reason(choice.get("finish_reason"))
    message = choice.get("message", {})
    if not isinstance(message, dict):
        return "", finish_reason, []
    return (
        _message_text(message.get("content", "")),
        finish_reason,
        _message_tool_calls(message.get("tool_calls")),
    )


def _message_text(content: object) -> str:
    """Join a message's text; list content keeps ``text``/``output_text`` parts."""
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return ""
    return "".join(
        text for part in content if (text := _text_part_value(part)) is not None
    )


def _text_part_value(part: object) -> str | None:
    if not isinstance(part, dict) or part.get("type") not in ("text", "output_text"):
        return None
    item = part.get("text")
    if isinstance(item, str):
        return item
    if isinstance(item, dict) and isinstance(item.get("value"), str):
        return item["value"]
    return None


def _message_tool_calls(raw_calls: object) -> list[dict[str, Any]]:
    """Return the well-formed tool calls of a message (others are dropped)."""
    if not isinstance(raw_calls, list):
        return []
    return [call for raw in raw_calls if (call := _tool_call(raw)) is not None]


def _tool_call(raw: object) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    function = raw.get("function")
    if not isinstance(function, dict):
        return None
    arguments = function.get("arguments", "")
    if isinstance(arguments, dict):
        arguments = json.dumps(arguments)
    if not isinstance(arguments, str):
        return None
    return {
        "id": str(raw.get("id", "") or ""),
        "name": str(function.get("name", "") or ""),
        "arguments": arguments,
    }
