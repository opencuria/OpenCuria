"""Provider adapter ABC and shared types for the agent harness.

Defines the contract every LLM provider adapter must implement:
``chat_stream`` yields incremental :class:`Delta` objects for a chat
completion request with optional tool support.
"""

from __future__ import annotations

import abc
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any, TypedDict, Unpack


@dataclass(frozen=True)
class LLMMessage:
    """A single chat message sent to or received from a provider."""

    role: str
    content: str | list[dict[str, Any]] | None = None
    tool_calls: list[dict[str, Any]] = field(default_factory=list)
    tool_call_id: str | None = None
    message_id: str = ""
    #: Skill instructions sent ahead of a user message. Kept apart until the
    #: message is hydrated: file references in them are not the user's.
    skill_context: str = ""


@dataclass(frozen=True)
class ToolSchema:
    """JSON-schema style tool definition for function calling."""

    name: str
    description: str
    parameters: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class Usage:
    """Token usage and billed cost reported by the provider."""

    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    cost: float = 0.0

    def merge(self, other: Usage) -> Usage:
        """Return a new usage with token counts and cost added together."""
        return Usage(
            prompt_tokens=self.prompt_tokens + other.prompt_tokens,
            completion_tokens=self.completion_tokens + other.completion_tokens,
            total_tokens=self.total_tokens + other.total_tokens,
            cost=self.cost + other.cost,
        )


@dataclass(frozen=True)
class Delta:
    """One incremental update from a streaming chat completion.

    Tool fragments in :attr:`tool_calls` carry a provider-local stream key
    in ``index`` (numeric content index for OpenAI Chat/Bedrock, string
    ``item_id`` for OpenAI Responses). The stream key is *not* the final
    tool-call ID: it only groups argument chunks while streaming, and the
    runner must never concatenate arguments of two different call IDs.
    """

    text: str = ""
    reasoning: str = ""
    tool_calls: tuple[dict[str, Any], ...] = ()
    usage: Usage | None = None
    finish_reason: str | None = None


class ProviderError(Exception):
    """Base error for all provider failures."""

    def __init__(self, message: str, *, provider: str = "") -> None:
        self.provider = provider
        super().__init__(message)


class HttpErrorContext(TypedDict, total=False):
    """HTTP response context a provider error may carry."""

    #: HTTP status code; absent: None (unknown).
    status_code: int | None
    #: Response headers (lowercased names); absent: none.
    response_headers: dict[str, str] | None
    #: Truncated raw response body for classification; absent: "".
    response_body: str
    #: Provider retry hint; absent: None (unknown).
    is_retryable: bool | None


class ProviderHttpError(ProviderError):
    """A provider failure with optional HTTP response context."""

    def __init__(
        self,
        message: str,
        *,
        provider: str = "",
        **context: Unpack[HttpErrorContext],
    ) -> None:
        """Create an error with optional HTTP response context.

        Args:
            message: Human-readable error description.
            provider: Provider name (e.g. ``"openrouter"``).
            **context: The response context (see :class:`HttpErrorContext`).
        """
        self.status_code: int | None = context.get("status_code")
        self.response_headers: dict[str, str] = dict(
            context.get("response_headers") or {}
        )
        self.response_body: str = context.get("response_body", "")
        self.is_retryable: bool | None = context.get("is_retryable")
        super().__init__(message, provider=provider)


class ProviderAuthError(ProviderHttpError):
    """Raised when the provider rejects credentials (401/403)."""


class ProviderRateLimitError(ProviderHttpError):
    """Raised when the provider rate-limits the request (429)."""


class ProviderTimeoutError(ProviderError):
    """Raised when the provider request times out."""


class ProviderHeaderTimeoutError(ProviderTimeoutError):
    """Raised when response headers do not arrive in time."""

    def __init__(
        self,
        message: str = "",
        *,
        provider: str = "",
        timeout_seconds: float = 0.0,
    ) -> None:
        ms = int(timeout_seconds * 1000)
        super().__init__(
            message or f"Provider response headers timed out after {ms}ms",
            provider=provider,
        )
        self.timeout_seconds = timeout_seconds


class ProviderStreamTimeoutError(ProviderTimeoutError):
    """Raised when the SSE stream goes idle between chunks."""

    def __init__(self, message: str = "", *, provider: str = "") -> None:
        super().__init__(message or "SSE read timed out", provider=provider)


class ProviderResponseError(ProviderHttpError):
    """Raised for malformed or unexpected provider responses."""


#: OpenCode ``headerTimeout`` default (ms → seconds).
DEFAULT_HEADER_TIMEOUT_SECONDS = 300.0

#: OpenCode ``chunkTimeout`` default (ms → seconds).
DEFAULT_CHUNK_TIMEOUT_SECONDS = 300.0


@dataclass(frozen=True)
class ChatOptions:
    """Optional per-request settings for a chat completion.

    Timeouts match OpenCode's fetch wrapper: wait up to
    ``header_timeout_seconds`` for response headers, then up to
    ``chunk_timeout_seconds`` of idle time between SSE chunks. ``None``
    or ``<= 0`` disables that phase. ``timeout_seconds`` is an optional
    wall-clock cap with no default.
    """

    temperature: float | None = None
    max_tokens: int | None = None
    header_timeout_seconds: float | None = DEFAULT_HEADER_TIMEOUT_SECONDS
    chunk_timeout_seconds: float | None = DEFAULT_CHUNK_TIMEOUT_SECONDS
    timeout_seconds: float | None = None
    reasoning_effort: str | None = None
    tool_choice: str | None = None


class ProviderAdapter(abc.ABC):
    """Abstract interface every LLM provider adapter must implement."""

    name: str = "base"

    @abc.abstractmethod
    def chat_stream(
        self,
        model: str,
        messages: list[LLMMessage],
        tools: list[ToolSchema],
        opts: ChatOptions | None = None,
    ) -> AsyncIterator[Delta]:
        """Stream a chat completion as incremental deltas.

        Args:
            model: Provider model identifier.
            messages: Conversation history.
            tools: Tools available for function calling.
            opts: Optional request settings.

        Yields:
            Incremental :class:`Delta` objects.

        Raises:
            ProviderError: On auth, rate-limit, timeout, or
                response failures.
        """
        raise NotImplementedError
