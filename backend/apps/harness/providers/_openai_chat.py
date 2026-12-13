"""OpenAI Chat Completions wire format shared by OpenRouter and compatible APIs.

Mirrors OpenCode ``openai-chat.ts``: assistant tool calls replay in OpenAI
shape, finish reasons normalize to harness reasons and usage honors the
reported total.
"""

from __future__ import annotations

import abc
import json
from collections.abc import AsyncIterator, Collection
from contextlib import AbstractAsyncContextManager
from typing import TYPE_CHECKING, Any

import httpx
import structlog
from typing_extensions import override

from ._lowering import project_openai_tool_schema
from ._streaming import StreamContext
from ._transport import guard_stream
from .base import (
    ChatOptions,
    Delta,
    LLMMessage,
    ProviderAdapter,
    ToolSchema,
    Usage,
)
from .egress import provider_client, validate_provider_base_url

if TYPE_CHECKING:
    from .egress import AsyncHttpClient

log = structlog.get_logger(__name__)


class OpenAIChatHttpAdapter(ProviderAdapter):
    """Base of the adapters for member-configured OpenAI chat endpoints.

    Subclasses build the request body and send it; the base validates the
    endpoint, scopes the pinned client and guards the reply (provider
    failures are logged, httpx errors mapped, see
    :func:`~._transport.guard_stream`).
    """

    #: Human provider label used in messages (e.g. ``OpenRouter``).
    label: str = ""

    def __init__(
        self,
        base_url: str,
        *,
        private_hosts: Collection[str],
        client: AsyncHttpClient | None,
    ) -> None:
        """Validate *base_url* against the egress policy.

        Args:
            base_url: Endpoint base URL (http/https with host).
            private_hosts: Operator-allowed private hosts (see :mod:`.egress`).
            client: Injected client (tests); requests otherwise go through
                :func:`~.egress.provider_client`.
        """
        self._private_hosts = frozenset(private_hosts)
        self._base_url = validate_provider_base_url(
            base_url, private_hosts=self._private_hosts
        )
        self._client = client

    def _connect(
        self, http_timeout: httpx.Timeout
    ) -> AbstractAsyncContextManager[AsyncHttpClient]:
        """Return the client scope for one request."""
        return provider_client(
            self._base_url,
            provider=self.name,
            http_timeout=http_timeout,
            private_hosts=self._private_hosts,
            client=self._client,
        )

    @override
    async def chat_stream(
        self,
        model: str,
        messages: list[LLMMessage],
        tools: list[ToolSchema],
        opts: ChatOptions | None = None,
    ) -> AsyncIterator[Delta]:
        """Send one chat request and yield its deltas (see :meth:`_send`)."""
        context = StreamContext.start(self.name, self.label, opts or ChatOptions())
        payload = self._build_payload(model, messages, tools, context.options)
        logger = log.bind(provider=self.name, model=model)
        async for delta in guard_stream(self._send(payload, context), context, logger):
            yield delta

    @abc.abstractmethod
    def _build_payload(
        self,
        model: str,
        messages: list[LLMMessage],
        tools: list[ToolSchema],
        opts: ChatOptions,
    ) -> dict[str, Any]:
        """Return the request body of one chat request."""

    @abc.abstractmethod
    def _send(
        self, payload: dict[str, Any], context: StreamContext
    ) -> AsyncIterator[Delta]:
        """Send *payload* and yield the deltas of the reply."""


def tools_payload(tools: list[ToolSchema]) -> list[dict[str, Any]]:
    """Return OpenAI ``function`` tool definitions."""
    return [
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


def apply_generation_options(payload: dict[str, Any], opts: ChatOptions) -> None:
    """Set ``tool_choice``, ``temperature`` and ``max_tokens`` of a request.

    ``auto``/``none``/``required`` pass verbatim, a tool name becomes
    ``{"type": "function", "function": {"name": ...}}``.
    """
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


def lower_tool_calls(tool_calls: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Replay harness tool calls as OpenAI ``function`` tool calls."""
    converted: list[dict[str, Any]] = []
    for call in tool_calls:
        if "function" in call and isinstance(call.get("function"), dict):
            converted.append(call)
            continue
        arguments = call.get("arguments", "")
        if isinstance(arguments, dict):
            arguments = json.dumps(arguments)
        converted.append(
            {
                "id": call.get("id", ""),
                "type": "function",
                "function": {
                    "name": call.get("name", ""),
                    "arguments": arguments,
                },
            }
        )
    return converted


def lower_message(message: LLMMessage) -> dict[str, Any]:
    """Lower an LLMMessage to the plain OpenAI chat wire format.

    String content passes through; list content keeps text and
    ``image_url`` parts (PNG data URLs included) verbatim.
    Tool-role messages keep ``tool_call_id``; assistant tool calls
    replay in OpenAI shape.
    """
    if message.role == "assistant" and message.tool_calls:
        data: dict[str, Any] = {"role": "assistant", "content": message.content}
        data["tool_calls"] = lower_tool_calls(message.tool_calls)
        if message.tool_call_id is not None:
            data["tool_call_id"] = message.tool_call_id
        return data
    data = {"role": message.role}
    if message.content is not None:
        data["content"] = message.content
    if message.tool_calls:
        data["tool_calls"] = list(message.tool_calls)
    if message.tool_call_id is not None:
        data["tool_call_id"] = message.tool_call_id
    return data


def map_finish_reason(finish_reason: object) -> str | None:
    """Normalize an OpenAI-Chat finish reason.

    Returns ``None`` only when no finish reason was provided; any other raw
    value maps to a known harness reason, falling back to ``"unknown"``.
    """
    if finish_reason is None:
        return None
    if finish_reason == "stop":
        return "stop"
    if finish_reason == "length":
        return "length"
    if finish_reason in ("content_filter", "content-filter"):
        return "content_filter"
    if finish_reason in ("function_call", "tool_calls"):
        return "tool_calls"
    return "unknown"


def map_usage(raw_usage: object, *, include_cost: bool = False) -> Usage | None:
    """Map an OpenAI-Chat usage block (honor the reported total).

    *include_cost* reads the provider-reported ``cost`` (OpenRouter).
    """
    if not isinstance(raw_usage, dict):
        return None
    prompt_tokens = int(raw_usage.get("prompt_tokens", 0) or 0)
    completion_tokens = int(raw_usage.get("completion_tokens", 0) or 0)
    reported_total = int(raw_usage.get("total_tokens", 0) or 0)
    cost = float(raw_usage.get("cost", 0.0) or 0.0) if include_cost else 0.0
    if reported_total > 0:
        total_tokens = reported_total
    elif prompt_tokens > 0 or completion_tokens > 0:
        total_tokens = prompt_tokens + completion_tokens
    else:
        total_tokens = 0
    return Usage(
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        total_tokens=total_tokens,
        cost=cost,
    )
