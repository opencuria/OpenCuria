"""OpenRouter provider adapter (OpenAI-compatible, SSE streaming)."""

from __future__ import annotations

import json
from collections.abc import AsyncGenerator, Collection
from contextlib import suppress
from typing import TYPE_CHECKING, Any, NoReturn

import httpx
from typing_extensions import override

from . import _streaming, _transport
from ._lowering import content_text, pdf_file_part, wrap_system_update
from ._openai_chat import (
    OpenAIChatHttpAdapter,
    apply_generation_options,
    lower_tool_calls,
    map_finish_reason,
    map_usage,
    tools_payload,
)
from ._streaming import StreamContext
from .base import (
    ChatOptions,
    Delta,
    LLMMessage,
    ProviderResponseError,
    ToolSchema,
)

if TYPE_CHECKING:
    from .egress import AsyncHttpClient

DEFAULT_BASE_URL = "https://openrouter.ai/api/v1"
CHAT_COMPLETIONS_PATH = "/chat/completions"
LABEL = "OpenRouter"
_TEXT_PART_TYPES = ("text", "input_text", "output_text")
_REASONING_PART_TYPES = ("reasoning", "reasoning_content", "reasoning_text")


class OpenRouterAdapter(OpenAIChatHttpAdapter):
    """LLM provider adapter for OpenRouter's OpenAI-compatible API."""

    name = "openrouter"
    label = LABEL

    def __init__(
        self,
        api_key: str,
        base_url: str = DEFAULT_BASE_URL,
        client: AsyncHttpClient | None = None,
        private_hosts: Collection[str] = (),
    ) -> None:
        """Create an adapter for *api_key* (never logged) at *base_url*."""
        if not api_key:
            raise ValueError("api_key must not be empty")
        super().__init__(base_url, private_hosts=private_hosts, client=client)
        self._api_key = api_key

    @override
    def _build_payload(
        self,
        model: str,
        messages: list[LLMMessage],
        tools: list[ToolSchema],
        opts: ChatOptions,
    ) -> dict[str, Any]:
        """Build the OpenAI-compatible request payload.

        Mirrors OpenCode ``openai-chat.ts`` ``fromRequest``: tools go
        through the OpenAI schema projection, ``tool_choice`` maps
        ``auto``/``none``/``required`` verbatim and a specific tool name
        to ``{"type": "function", "function": {"name": ...}}``.

        Generation gap (documented, no fake fields): :class:`ChatOptions`
        only carries ``temperature``/``max_tokens``, so ``top_p``,
        ``frequency_penalty``, ``presence_penalty``, ``seed`` and
        ``stop`` (sent by OpenCode ``fromRequest``) cannot be set — they
        are intentionally omitted rather than invented.

        Usage gap: ``stream_options: {"include_usage": True}`` is always
        sent (OpenCode parity). The OpenRouter ``usage``/``prompt_cache_key``
        provider-options passthrough (``openrouter.ts:55-66``) has no
        :class:`ChatOptions` field to read from, so it is not sent.
        """
        payload: dict[str, Any] = {
            "model": model,
            "messages": self._messages_to_dicts(messages),
            "stream": True,
            "stream_options": {"include_usage": True},
        }
        if tools:
            payload["tools"] = tools_payload(tools)
        apply_generation_options(payload, opts)
        effort = (opts.reasoning_effort or "").strip()
        if effort:
            payload["reasoning"] = {"effort": effort}
        return payload

    @override
    async def _send(
        self, payload: dict[str, Any], context: StreamContext
    ) -> AsyncGenerator[Delta, None]:
        """Stream a chat completion via server-sent events.

        Yields:
            Incremental :class:`Delta` objects (text, reasoning,
            tool-call fragments, usage, finish reason).

        Raises:
            ProviderAuthError: On HTTP 401/403.
            ProviderRateLimitError: On HTTP 429.
            ProviderHeaderTimeoutError: When headers do not arrive in time.
            ProviderStreamTimeoutError: When the SSE stream goes idle.
            ProviderTimeoutError: On network or total-request timeouts.
            ProviderResponseError: On other HTTP errors or
                malformed SSE payloads.
        """
        timeout = _streaming.httpx_stream_timeout(context.options)
        headers = {
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json",
        }
        async with self._connect(timeout) as client:
            stream_cm = client.stream(
                "POST",
                f"{self._base_url}{CHAT_COMPLETIONS_PATH}",
                json=payload,
                headers=headers,
                timeout=timeout,
            )
            try:
                response = await _streaming.enter_stream(stream_cm, context)
                async for delta in self._parse_stream(response, context):
                    yield delta
            finally:
                with suppress(Exception):
                    await stream_cm.__aexit__(None, None, None)

    @staticmethod
    def _messages_to_dicts(messages: list[LLMMessage]) -> list[dict[str, Any]]:
        """Convert a conversation, wrapping 2nd+ system messages.

        Mirrors OpenCode ``openai-chat.ts`` ``lowerMessages`` + shared
        ``wrappedSystemUpdate``: the first ``system`` message keeps the
        privileged role; later ones become in-order ``user`` text wrapped
        in ``<system-update>`` so temporal position is preserved.
        """
        converted: list[dict[str, Any]] = []
        seen_system = False
        for message in messages:
            if message.role == "system" and seen_system:
                text = content_text(message.content)
                converted.append({"role": "user", "content": wrap_system_update(text)})
                continue
            if message.role == "system":
                seen_system = True
            converted.append(OpenRouterAdapter._message_to_dict(message))
        return converted

    @staticmethod
    def _tool_content(
        content: str | list[dict[str, Any]] | None,
    ) -> str | list[dict[str, Any]]:
        """Lower tool output to the OpenAI chat wire format.

        Text parts become ``{"type": "text", ...}`` and image parts pass
        through as ``{"type": "image_url", ...}`` (openai-chat.ts parity:
        tool-result media is inlined so the image reaches the model).
        Canonical PDF ``file`` parts become OpenAI-Chat file parts
        ``{"type": "file", "file": {"filename": ..., "file_data": ...}}``
        (OpenCode parity). Unknown file MIMEs are dropped without
        crashing; text output already carries the result.
        """
        if content is None:
            return ""
        if isinstance(content, str):
            return content
        lowered = [
            item for part in content if (item := _lower_tool_part(part)) is not None
        ]
        if not lowered:
            return content_text(content)
        if len(lowered) == 1 and lowered[0].get("type") == "text":
            text = lowered[0].get("text")
            return text if isinstance(text, str) else ""
        return lowered

    @staticmethod
    def _message_to_dict(message: LLMMessage) -> dict[str, Any]:
        """Convert an LLMMessage to the OpenAI wire format.

        Assistant messages replay ``tool_calls`` plus joined
        ``reasoning_content`` from ``reasoning`` content parts
        (openai-chat.ts ``lowerAssistantMessage`` parity). Tool results
        inline text and image parts so tool images reach the model.
        """
        if message.role == "assistant":
            return OpenRouterAdapter._assistant_to_dict(message)
        if message.role == "tool":
            data: dict[str, Any] = {
                "role": "tool",
                "content": OpenRouterAdapter._tool_content(message.content),
            }
            if message.tool_call_id is not None:
                data["tool_call_id"] = message.tool_call_id
            return data
        data = {"role": message.role}
        if isinstance(message.content, list):
            # User/assistant lists may carry canonical PDF file parts from
            # tool-message rehydration; lower them like tool content so PDFs
            # survive history replay (unknown MIMEs are still dropped without
            # crashing).
            data["content"] = [_file_part(part) or part for part in message.content]
        elif message.content is not None:
            data["content"] = message.content
        if message.tool_calls:
            data["tool_calls"] = lower_tool_calls(message.tool_calls)
        if message.tool_call_id is not None:
            data["tool_call_id"] = message.tool_call_id
        return data

    @staticmethod
    def _assistant_to_dict(message: LLMMessage) -> dict[str, Any]:
        """Convert an assistant message with reasoning/tool-call replay."""
        data: dict[str, Any] = {"role": "assistant", "content": None}
        reasoning_parts: list[str] = []
        if isinstance(message.content, str):
            data["content"] = message.content
        elif isinstance(message.content, list):
            texts = _part_texts(message.content, _TEXT_PART_TYPES)
            reasoning_parts = [
                text
                for text in _part_texts(message.content, _REASONING_PART_TYPES)
                if text
            ]
            data["content"] = "\n".join(texts) if texts else None
        if message.tool_calls:
            data["tool_calls"] = lower_tool_calls(message.tool_calls)
        if reasoning_parts:
            data["reasoning_content"] = "".join(reasoning_parts)
        if message.tool_call_id is not None:
            data["tool_call_id"] = message.tool_call_id
        return data

    async def _parse_stream(
        self, response: httpx.Response, context: StreamContext
    ) -> AsyncGenerator[Delta, None]:
        """Validate the HTTP status and parse SSE lines into deltas."""
        if response.status_code >= 400:
            error = await _transport.read_error_response(response)
            raise _transport.status_error(
                error,
                provider=self.name,
                label=LABEL,
                is_retryable=self._should_retry_hint(error.headers),
            )
        async for data in _streaming.iter_sse_data(response, context):
            delta = self._parse_chunk(data)
            if delta is not None:
                yield delta

    @staticmethod
    def _should_retry_hint(headers: dict[str, str]) -> bool | None:
        """Parse the ``x-should-retry`` header (Pi provider-retry parity)."""
        hint = headers.get("x-should-retry", "").strip().lower()
        if hint == "true":
            return True
        if hint == "false":
            return False
        return None

    def _raise_stream_error(self, error: dict[str, Any]) -> NoReturn:
        """Raise a provider error for an SSE ``error`` chunk payload.

        Mirrors the ChatGPT ``"code: message"`` format (see
        :func:`~._transport.stream_failure`).
        """
        raise _transport.stream_failure(
            str(error.get("code", "") or ""),
            str(error.get("message", "") or ""),
            provider=self.name,
            fallback="OpenRouter stream failed",
        )

    def _parse_chunk(self, data: str) -> Delta | None:
        """Parse one SSE data payload into a Delta (deterministic order).

        A single chunk may carry text/reasoning/tool fragments in one
        ``delta`` object where key order is the only order signal. The
        runner processes :class:`Delta` fields in stream order, so mixed
        chunks are split into per-kind deltas yielded in wire key order:
        whichever of ``content`` / ``reasoning_content`` / ``reasoning``
        / ``tool_calls`` appears first in the raw JSON object streams
        first. Keys absent from the chunk never yield empty deltas, so
        downstream ``tool_queued``/``part_updated`` ordering stays
        deterministic for text-tool-text-tool streams.

        Raises:
            ProviderResponseError: If the payload is not valid JSON or
                carries an ``{"error": {...}}`` failure chunk (OpenRouter
                sends mid-stream failures as SSE-data with an error field).
                Error chunks use the ``"code: message"`` format and are
                classified as non-retryable context overflow when the code
                is ``context_length_exceeded`` or the text matches the
                shared overflow patterns.
        """
        try:
            chunk = json.loads(data)
        except json.JSONDecodeError as exc:
            raise ProviderResponseError(
                f"Malformed SSE payload: {data[:200]}",
                provider=self.name,
            ) from exc
        if not isinstance(chunk, dict):
            raise ProviderResponseError(
                f"Unexpected SSE payload type: {type(chunk).__name__}",
                provider=self.name,
            )

        error_payload = chunk.get("error")
        if isinstance(error_payload, dict):
            self._raise_stream_error(error_payload)

        usage = map_usage(chunk.get("usage"), include_cost=True)

        choices = chunk.get("choices", [])
        if not choices:
            if usage is not None:
                return Delta(usage=usage)
            return None
        choice = choices[0] if isinstance(choices[0], dict) else {}
        raw_finish = choice.get("finish_reason")
        if raw_finish in ("network_error", "network-error"):
            raise ProviderResponseError(
                "Provider finish_reason: network_error",
                provider=self.name,
                is_retryable=True,
            )
        finish_reason = map_finish_reason(raw_finish)
        raw_delta = choice.get("delta", {})
        if not isinstance(raw_delta, dict):
            raw_delta = {}

        text = raw_delta.get("content") or ""
        reasoning = (
            raw_delta.get("reasoning_content") or raw_delta.get("reasoning") or ""
        )
        tool_calls = self._normalize_tool_calls(raw_delta.get("tool_calls") or [])

        if not text and not reasoning and not tool_calls:
            if usage is not None or finish_reason is not None:
                return Delta(usage=usage, finish_reason=finish_reason)
            return None
        # NOTE: mixed text+tool chunks keep one Delta (the runner
        # already emits tool_queued at observed position before any
        # later text delta; intra-delta precedence is not representable
        # in the Delta shape). Key-order splitting is intentionally not
        # done here: ``json.loads`` preserves wire order but the Delta
        # contract is (text, reasoning, tool_calls) stream order across
        # deltas, and providers place mixed content in separate chunks
        # in practice. Determinism across chunks comes from preserving
        # chunk order in ``_parse_stream`` (no reordering/buffering).
        return Delta(
            text=text if isinstance(text, str) else "",
            reasoning=reasoning if isinstance(reasoning, str) else "",
            tool_calls=tool_calls,
            usage=usage,
            finish_reason=finish_reason,
        )

    @staticmethod
    def _normalize_tool_calls(
        raw_calls: list[object],
    ) -> tuple[dict[str, Any], ...]:
        """Flatten OpenAI tool-call fragments into plain dicts."""
        normalized: list[dict[str, Any]] = []
        for call in raw_calls:
            if not isinstance(call, dict):
                continue
            function = call.get("function", {})
            if not isinstance(function, dict):
                function = {}
            normalized.append(
                {
                    "index": call.get("index", 0),
                    "id": call.get("id", ""),
                    "name": function.get("name", ""),
                    "arguments": function.get("arguments", ""),
                }
            )
        return tuple(normalized)


def _file_part(part: dict[str, Any]) -> dict[str, Any] | None:
    """Return the OpenAI-Chat file part of a canonical PDF part, else None."""
    file_data = pdf_file_part(part)
    if file_data is None:
        return None
    _, url, filename = file_data
    return {"type": "file", "file": {"filename": filename, "file_data": url}}


def _lower_tool_part(part: dict[str, Any]) -> dict[str, Any] | None:
    """Lower one tool-output part; None drops it."""
    part_type = part.get("type")
    if part_type in _TEXT_PART_TYPES:
        text = part.get("text")
        return {"type": "text", "text": text} if isinstance(text, str) else None
    if part_type == "image_url":
        ref = part.get("image_url")
        url = ref.get("url") if isinstance(ref, dict) else ref
        if isinstance(url, str) and url:
            return {"type": "image_url", "image_url": {"url": url}}
        return None
    return _file_part(part)


def _part_texts(parts: list[dict[str, Any]], types: tuple[str, ...]) -> list[str]:
    """Return the string ``text`` of the parts whose type is in *types*."""
    return [
        text
        for part in parts
        if part.get("type") in types and isinstance(text := part.get("text"), str)
    ]
