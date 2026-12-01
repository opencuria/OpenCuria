"""
OpenAI-compatible provider adapter (non-streaming chat completions).

Small generic adapter for self-hosted / HuggingFace UI-TARS style
endpoints: ``POST {base_url}/chat/completions`` with ``stream: False``.
Multimodal ``LLMMessage`` payloads (incl. PNG data URLs) and optional
``temperature`` are forwarded;
standard OpenAI function schemas are sent when *tools* are given but
manually configured models are catalogued with ``supports_tools=False``.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Collection
from typing import Any

import httpx
import structlog

from . import _streaming, _transport
from ._lowering import project_openai_tool_schema
from ._openai_chat import lower_message, map_finish_reason, map_usage
from .base import (
    ChatOptions,
    Delta,
    LLMMessage,
    ProviderAdapter,
    ProviderAuthError,
    ProviderRateLimitError,
    ProviderResponseError,
    ProviderTimeoutError,
    ToolSchema,
)
from .egress import (
    MAX_RESPONSE_BYTES,
    provider_client,
    read_error_text,
    read_limited,
    validate_provider_base_url,
)

log = structlog.get_logger(__name__)

CHAT_COMPLETIONS_PATH = "/chat/completions"


def validate_base_url(base_url: str, *, private_hosts: Collection[str] = ()) -> str:
    """Validate an http/https base URL; return it without trailing slash.

    Shared by the adapter constructor and the service layer (see
    :func:`~.egress.validate_provider_base_url`). Raises ``ValueError``.
    """
    return validate_provider_base_url(base_url, private_hosts=private_hosts)


class OpenAICompatibleAdapter(ProviderAdapter):
    """Generic OpenAI-compatible chat-completions adapter (no streaming)."""

    name = "openai-compatible"

    def __init__(
        self,
        base_url: str,
        api_key: str = "",
        client: httpx.AsyncClient | None = None,
        private_hosts: Collection[str] = (),
    ) -> None:
        """Create an adapter.

        Args:
            base_url: Endpoint base URL (required, http/https with host).
            api_key: Optional bearer token (empty = no auth header).
            client: Optional shared httpx client (mainly for tests); without
                one, requests go through :func:`~.egress.provider_client`.
            private_hosts: Operator-allowed private hosts (see :mod:`.egress`).
        """
        cleaned = (base_url or "").strip()
        if not cleaned:
            raise ValueError("base_url must not be empty")
        self._private_hosts = frozenset(private_hosts)
        self._base_url = validate_base_url(cleaned, private_hosts=self._private_hosts)
        self._api_key = api_key or ""
        self._client = client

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
            payload["tools"] = [
                {
                    "type": "function",
                    "function": {
                        "name": tool.name,
                        "description": tool.description,
                        "parameters": project_openai_tool_schema(tool.parameters),
                    },
                }
                for tool in tools
            ]
        if opts.tool_choice:
            if opts.tool_choice in ("auto", "none", "required"):
                payload["tool_choice"] = opts.tool_choice
            else:
                payload["tool_choice"] = {
                    "type": "function",
                    "function": {"name": opts.tool_choice},
                }
        if opts.temperature is not None:
            payload["temperature"] = opts.temperature
        if opts.max_tokens is not None:
            payload["max_tokens"] = opts.max_tokens
        return payload

    async def chat_stream(
        self,
        model: str,
        messages: list[LLMMessage],
        tools: list[ToolSchema],
        opts: ChatOptions | None = None,
    ) -> AsyncIterator[Delta]:
        """POST one non-streaming completion; yield it as a single delta.

        Raises:
            ProviderAuthError: On HTTP 401/403.
            ProviderRateLimitError: On HTTP 429.
            ProviderTimeoutError: On network/total-request timeouts.
            ProviderResponseError: On other HTTP errors or malformed bodies.
        """
        options = opts or ChatOptions()
        payload = self._build_payload(model, messages, tools, options)
        headers = {"Content-Type": "application/json"}
        if self._api_key:
            headers["Authorization"] = f"Bearer {self._api_key}"
        url = f"{self._base_url}{CHAT_COMPLETIONS_PATH}"
        timeout = _streaming.httpx_stream_timeout(options)
        logger = log.bind(provider=self.name, model=model)
        deadline = _streaming.stream_deadline(options)

        async def _fetch(
            client: httpx.AsyncClient,
        ) -> tuple[int, dict[str, str], bytes, str]:
            """Return status, headers, a bounded body and an error excerpt."""
            async with client.stream(
                "POST", url, json=payload, headers=headers, timeout=timeout
            ) as response:
                status = response.status_code
                response_headers = _transport.response_headers(response)
                if status >= 400:
                    error = await read_error_text(
                        response, _transport.RESPONSE_BODY_MAX_CHARS
                    )
                    return status, response_headers, b"", error
                body = await read_limited(
                    response,
                    MAX_RESPONSE_BYTES,
                    provider=self.name,
                    label="OpenAI-compatible",
                )
                return status, response_headers, body, ""

        async def _run(client: httpx.AsyncClient) -> AsyncIterator[Delta]:
            import asyncio
            import time

            # Non-streaming total deadline: wait at most
            # min(header, remaining total) for the whole response, like the
            # streaming adapters combine phase + deadline
            # (see _streaming.effective_timeout).
            effective = _streaming.effective_timeout(
                options.header_timeout_seconds, deadline
            )
            try:
                if effective is None:
                    status, response_headers, body, error = await _fetch(client)
                else:
                    status, response_headers, body, error = await asyncio.wait_for(
                        _fetch(client), timeout=effective
                    )
            except TimeoutError as exc:
                raise _streaming.header_or_total_timeout(
                    provider=self.name,
                    label="OpenAI-compatible",
                    deadline=deadline,
                    total_timeout=options.timeout_seconds,
                    waited=_streaming.positive_timeout(options.header_timeout_seconds),
                ) from exc
            except httpx.TimeoutException as exc:
                raise ProviderTimeoutError(
                    "OpenAI-compatible request timed out",
                    provider=self.name,
                ) from exc
            except httpx.HTTPError as exc:
                raise _transport.map_httpx_error(
                    exc, provider=self.name, label="OpenAI-compatible"
                ) from exc
            if status >= 400:
                raise _transport.status_error(
                    status,
                    response_headers,
                    error,
                    provider=self.name,
                    label="OpenAI-compatible",
                )
            if deadline is not None and (deadline - time.monotonic()) <= 0:
                total = _streaming.positive_timeout(options.timeout_seconds) or 0.0
                raise ProviderTimeoutError(
                    f"OpenAI-compatible request timed out after {int(total * 1000)}ms",
                    provider=self.name,
                )
            yield self._parse_response(status, body)

        try:
            if self._client is not None:
                async for delta in _run(self._client):
                    yield delta
            else:
                async with provider_client(
                    self._base_url,
                    provider=self.name,
                    timeout=timeout,
                    private_hosts=self._private_hosts,
                ) as client:
                    async for delta in _run(client):
                        yield delta
        except ProviderAuthError:
            logger.warning("provider_auth_error")
            raise
        except ProviderRateLimitError:
            logger.warning("provider_rate_limit_error")
            raise
        except ProviderTimeoutError:
            logger.warning("provider_timeout")
            raise
        except ProviderResponseError:
            logger.warning("provider_response_error")
            raise
        except httpx.HTTPError as exc:
            mapped = _transport.map_httpx_error(
                exc, provider=self.name, label="OpenAI-compatible"
            )
            if isinstance(mapped, ProviderTimeoutError):
                logger.warning("provider_timeout")
            else:
                logger.warning("provider_http_error")
            raise mapped from exc

    def _parse_response(self, status_code: int, raw: bytes) -> Delta:
        """Parse a non-streaming chat-completions body into one delta."""
        try:
            body = json.loads(raw)
        except ValueError as exc:
            raise ProviderResponseError(
                "OpenAI-compatible response was not JSON",
                provider=self.name,
                status_code=status_code,
            ) from exc
        if not isinstance(body, dict):
            raise ProviderResponseError(
                "OpenAI-compatible response was not an object",
                provider=self.name,
                status_code=status_code,
            )
        error_payload = body.get("error")
        if isinstance(error_payload, dict):
            message = str(error_payload.get("message", "") or "request failed")
            raise ProviderResponseError(
                f"OpenAI-compatible error: {message}",
                provider=self.name,
                status_code=status_code,
                response_body=message[: _transport.RESPONSE_BODY_MAX_CHARS],
            )
        choices = body.get("choices", [])
        text = ""
        finish_reason: str | None = None
        tool_calls: list[dict[str, Any]] = []
        if isinstance(choices, list) and choices:
            choice = choices[0] if isinstance(choices[0], dict) else {}
            raw_finish = choice.get("finish_reason")
            finish_reason = map_finish_reason(raw_finish)
            message = choice.get("message", {})
            if isinstance(message, dict):
                content = message.get("content", "")
                if isinstance(content, str):
                    text = content
                elif isinstance(content, list):
                    parts: list[str] = []
                    for part in content:
                        if not isinstance(part, dict):
                            continue
                        if part.get("type") in ("text", "output_text"):
                            item = part.get("text")
                            if isinstance(item, str):
                                parts.append(item)
                            elif isinstance(item, dict) and isinstance(
                                item.get("value"), str
                            ):
                                parts.append(item["value"])
                    text = "".join(parts)
                raw_tool_calls = message.get("tool_calls")
                if isinstance(raw_tool_calls, list):
                    for raw_call in raw_tool_calls:
                        if not isinstance(raw_call, dict):
                            continue
                        function = raw_call.get("function")
                        if not isinstance(function, dict):
                            continue
                        name = str(function.get("name", "") or "")
                        arguments = function.get("arguments", "")
                        if isinstance(arguments, dict):
                            arguments = json.dumps(arguments)
                        if not isinstance(arguments, str):
                            continue
                        tool_calls.append(
                            {
                                "id": str(raw_call.get("id", "") or ""),
                                "name": name,
                                "arguments": arguments,
                            }
                        )
        usage = map_usage(body.get("usage"))
        if not text and not tool_calls and usage is None and finish_reason is None:
            raise ProviderResponseError(
                "OpenAI-compatible response had no choices or usage",
                provider=self.name,
                status_code=status_code,
            )
        return Delta(
            text=text,
            tool_calls=tuple(tool_calls),
            usage=usage,
            finish_reason=finish_reason,
        )
