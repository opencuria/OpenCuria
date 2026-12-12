"""Amazon Bedrock provider adapter (Converse Stream API)."""

from __future__ import annotations

import asyncio
import re
from collections.abc import (
    AsyncGenerator,
    AsyncIterable,
    AsyncIterator,
    Callable,
    MutableMapping,
)
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass, field
from typing import Any, Protocol

import aioboto3
import structlog
from botocore import UNSIGNED
from botocore.config import Config
from botocore.exceptions import ClientError
from structlog.typing import FilteringBoundLogger
from typing_extensions import override

from . import _streaming, _transport
from ._streaming import StreamContext
from .base import (
    ChatOptions,
    Delta,
    LLMMessage,
    ProviderAdapter,
    ProviderAuthError,
    ProviderError,
    ProviderRateLimitError,
    ProviderResponseError,
    ProviderTimeoutError,
    ToolSchema,
    Usage,
)
from .bedrock_converse import BEDROCK_PROVIDER, DEFAULT_REGION, build_converse_body
from .context_errors import is_context_overflow_error

log = structlog.get_logger(__name__)

LABEL = "Bedrock"
AUTH_SETTINGS_MESSAGE = "Check Bedrock credentials in organization settings."
#: botocore requires key values even when bearer auth skips SigV4 signing.
_UNSIGNED_KEY_PLACEHOLDER = "unused"

ConverseEvents = AsyncIterable[dict[str, Any]]


class _SignableRequest(Protocol):
    headers: MutableMapping[str, str]


class _EventHooks(Protocol):
    def register_first(
        self, event_name: str, handler: Callable[..., None]
    ) -> object: ...


class _ClientMeta(Protocol):
    @property
    def events(self) -> _EventHooks: ...


class ConverseClient(Protocol):
    """The ``bedrock-runtime`` client surface the adapter uses."""

    @property
    def meta(self) -> _ClientMeta:
        """Return the client metadata holding the event hooks."""
        ...

    async def converse_stream(self, **kwargs: object) -> dict[str, Any]:
        """Start a Converse stream; the response carries it under ``stream``."""
        ...


@dataclass(frozen=True)
class ClientOptions:
    """What the adapter opens the ``bedrock-runtime`` client with."""

    region_name: str
    endpoint_url: str | None
    aws_access_key_id: str = field(repr=False)
    aws_secret_access_key: str = field(repr=False)
    aws_session_token: str | None = field(default=None, repr=False)
    #: Bearer auth: botocore must not sign (a before-sign hook adds the header).
    unsigned: bool = False


#: Opens the ``bedrock-runtime`` client (tests inject fakes).
ClientOpener = Callable[[ClientOptions], AbstractAsyncContextManager[ConverseClient]]


def open_bedrock_client(
    options: ClientOptions,
) -> AbstractAsyncContextManager[ConverseClient]:
    """Open aioboto3's ``bedrock-runtime`` client with *options*."""
    return aioboto3.Session().client(
        "bedrock-runtime",
        region_name=options.region_name,
        endpoint_url=options.endpoint_url,
        aws_access_key_id=options.aws_access_key_id,
        aws_secret_access_key=options.aws_secret_access_key,
        aws_session_token=options.aws_session_token,
        config=Config(signature_version=UNSIGNED) if options.unsigned else None,
    )


def _is_daily_token_quota(message: str) -> bool:
    """Return True when a throttle message is a daily token cap."""
    return bool(re.search(r"tokens per day", message, re.I))


class _ToolCallState:
    """Accumulates one in-flight Bedrock tool-use block."""

    def __init__(self, tool_use_id: str, name: str, index: int) -> None:
        self.tool_use_id = tool_use_id
        self.name = name
        self.index = index
        self.input_parts: list[str] = []

    def append_input(self, fragment: str) -> None:
        """Append a partial JSON input fragment."""
        if fragment:
            self.input_parts.append(fragment)


class _ConverseStream:
    """Scratch state of one Converse stream."""

    def __init__(self) -> None:
        self.active_tools: dict[int, _ToolCallState] = {}
        self.pending_finish: str | None = None
        self.pending_usage: Usage | None = None
        self.has_tool_calls = False

    def final_delta(self) -> Delta | None:
        """Return the closing delta once the stream ended, if anything is due.

        OpenCode onHalt parity (bedrock-converse.ts:622-623): a pending
        "stop" with tool calls observed becomes "tool_calls" so the runner
        dispatches tools.
        """
        if self.pending_finish is None and self.pending_usage is None:
            return None
        reason = self.pending_finish or "stop"
        if reason == "stop" and self.has_tool_calls:
            reason = "tool_calls"
        return Delta(usage=self.pending_usage, finish_reason=reason)


class BedrockAdapter(ProviderAdapter):
    """LLM provider adapter for Amazon Bedrock Converse Stream."""

    name = BEDROCK_PROVIDER

    def __init__(
        self,
        credentials: dict[str, Any],
        region: str = DEFAULT_REGION,
        endpoint_url: str | None = None,
        open_client: ClientOpener = open_bedrock_client,
    ) -> None:
        """Create an adapter.

        Args:
            credentials: Either SigV4 keys
                (``access_key_id``, ``secret_access_key``, optional
                ``session_token``) or ``bearer_token`` for API-key auth.
            region: AWS region for the Bedrock runtime endpoint.
            endpoint_url: Optional custom Bedrock endpoint override.
            open_client: Opens the ``bedrock-runtime`` client (tests inject
                fakes).
        """
        self._credentials = dict(credentials)
        self._region = region or DEFAULT_REGION
        self._endpoint_url = endpoint_url
        self._open_client = open_client
        self._bearer_token = str(self._credentials.get("bearer_token", "") or "")

    @override
    async def chat_stream(
        self,
        model: str,
        messages: list[LLMMessage],
        tools: list[ToolSchema],
        opts: ChatOptions | None = None,
    ) -> AsyncIterator[Delta]:
        """Stream a chat completion via Bedrock Converse Stream.

        Yields:
            Incremental :class:`Delta` objects (text, reasoning, tool calls,
            usage, finish reason).

        Raises:
            ProviderAuthError: On invalid or expired credentials.
            ProviderRateLimitError: On throttling (429).
            ProviderTimeoutError: On request or stream idle timeouts.
            ProviderResponseError: On validation or server errors.
        """
        context = StreamContext.start(self.name, LABEL, opts or ChatOptions())
        body = build_converse_body(
            model, messages, tools, context.options, region=self._region
        )
        logger = log.bind(provider=self.name, model=body["modelId"])
        try:
            async for delta in self._stream(body, context):
                yield delta
        except ProviderError as exc:
            _transport.log_failure(exc, logger)
            raise
        except ClientError as exc:
            logger.warning("provider_client_error")
            raise self._map_client_error(exc) from exc
        except Exception as exc:
            raise self._unexpected_error(exc, logger) from exc

    def _unexpected_error(
        self, exc: Exception, logger: FilteringBoundLogger
    ) -> ProviderError:
        """Map an unexpected SDK failure; connection drops stay retryable."""
        logger.warning("provider_unexpected_error")
        mapped = _transport.map_os_transport_error(exc, provider=self.name, label=LABEL)
        if mapped is not None:
            return mapped
        return ProviderResponseError(
            f"Bedrock request failed: {exc}", provider=self.name
        )

    async def _stream(
        self, body: dict[str, Any], context: StreamContext
    ) -> AsyncGenerator[Delta, None]:
        async with self._open_client(self._client_options()) as client:
            if self._bearer_token:
                self._register_bearer_auth(client, self._bearer_token)
            response = await self._open_stream(client, body, context)
            stream = response.get("stream")
            if stream is None:
                raise ProviderResponseError(
                    "Bedrock converse_stream returned no stream",
                    provider=self.name,
                )
            async for delta in self._parse_stream(stream, context):
                yield delta

    async def _open_stream(
        self, client: ConverseClient, body: dict[str, Any], context: StreamContext
    ) -> dict[str, Any]:
        """Start the Converse stream within the header timeout."""
        header_timeout = context.header_timeout()
        try:
            if header_timeout is None:
                return await client.converse_stream(**body)
            return await asyncio.wait_for(
                client.converse_stream(**body), timeout=header_timeout
            )
        except TimeoutError as exc:
            raise ProviderTimeoutError(
                "Bedrock request timed out waiting for stream",
                provider=self.name,
            ) from exc

    def _client_options(self) -> ClientOptions:
        """Build the ``bedrock-runtime`` client options from the credentials."""
        endpoint_url = self._endpoint_url or None
        if self._bearer_token:
            # Bearer auth: use UNSIGNED so botocore skips SigV4; a before-sign
            # handler injects ``Authorization: Bearer <token>`` instead.
            return ClientOptions(
                region_name=self._region,
                endpoint_url=endpoint_url,
                aws_access_key_id=_UNSIGNED_KEY_PLACEHOLDER,
                aws_secret_access_key=_UNSIGNED_KEY_PLACEHOLDER,
                unsigned=True,
            )
        access_key = str(self._credentials.get("access_key_id", "") or "")
        secret_key = str(self._credentials.get("secret_access_key", "") or "")
        if not access_key or not secret_key:
            raise ProviderAuthError(
                AUTH_SETTINGS_MESSAGE,
                provider=self.name,
                is_retryable=False,
            )
        session_token = self._credentials.get("session_token")
        return ClientOptions(
            region_name=self._region,
            endpoint_url=endpoint_url,
            aws_access_key_id=access_key,
            aws_secret_access_key=secret_key,
            aws_session_token=str(session_token) if session_token else None,
        )

    @staticmethod
    def _register_bearer_auth(client: ConverseClient, bearer_token: str) -> None:
        """Register a before-sign hook that injects Bedrock bearer auth.

        Bedrock API keys use ``Authorization: Bearer …`` instead of SigV4.
        ``Config(signature_version=UNSIGNED)`` prevents the SigV4 signer from
        running; this handler sets the bearer header on the unsigned request.
        """

        def _inject_bearer(request: _SignableRequest, **_event: object) -> None:
            request.headers["Authorization"] = f"Bearer {bearer_token}"

        client.meta.events.register_first(
            "before-sign.bedrock-runtime.ConverseStream",
            _inject_bearer,
        )

    async def _parse_stream(
        self, stream: ConverseEvents, context: StreamContext
    ) -> AsyncGenerator[Delta, None]:
        """Parse Converse Stream events into harness deltas."""
        state = _ConverseStream()
        # aiobotocore AioEventStream is an async iterable whose __anext__
        # is an async generator (yield). anext(stream) therefore returns
        # that generator, which cannot be awaited. aiter() is what
        # ``async for`` uses and yields a real async iterator.
        iterator = aiter(stream)
        while True:
            event = await self._next_event(iterator, context)
            if event is None:
                final = state.final_delta()
                if final is not None:
                    yield final
                return
            for delta in self._event_to_deltas(event, state.active_tools):
                if delta.tool_calls:
                    state.has_tool_calls = True
                yield delta
            stream_error = self._stream_error_from_event(event)
            if stream_error is not None:
                raise stream_error
            self._note_stop_and_usage(event, state)

    async def _next_event(
        self, iterator: AsyncIterator[dict[str, Any]], context: StreamContext
    ) -> dict[str, Any] | None:
        """Return the next event within the idle timeout; None at the end."""
        timeout = _streaming.effective_timeout(
            context.options.chunk_timeout_seconds, context.deadline
        )
        try:
            if timeout is None:
                return await anext(iterator)
            return await asyncio.wait_for(anext(iterator), timeout=timeout)
        except StopAsyncIteration:
            return None
        except TimeoutError as exc:
            raise context.total_timeout_error() or ProviderTimeoutError(
                "Bedrock stream idle timeout", provider=self.name
            ) from exc

    def _note_stop_and_usage(
        self, event: dict[str, Any], state: _ConverseStream
    ) -> None:
        stop = event.get("messageStop")
        if isinstance(stop, dict):
            state.pending_finish = self._map_finish_reason(
                str(stop.get("stopReason", "") or "")
            )
        metadata = event.get("metadata")
        if isinstance(metadata, dict):
            state.pending_usage = self._map_usage(metadata.get("usage"))

    @staticmethod
    def _event_to_deltas(
        event: dict[str, Any],
        active_tools: dict[int, _ToolCallState],
    ) -> list[Delta]:
        """Map one Converse stream event to zero or more deltas."""
        deltas: list[Delta] = []
        started = _tool_started(event.get("contentBlockStart"), active_tools)
        if started is not None:
            deltas.append(started)
        deltas.extend(_block_deltas(event.get("contentBlockDelta"), active_tools))
        finished = _tool_finished(event.get("contentBlockStop"), active_tools)
        if finished is not None:
            deltas.append(finished)
        return deltas

    def _stream_error_from_event(
        self, event: dict[str, Any]
    ) -> ProviderResponseError | ProviderRateLimitError | None:
        """Map provider errors encoded in stream exception events.

        OpenCode ``bedrock-converse.ts`` parity: throttling is retryable,
        internal/server/stream errors are retryable, and validation errors
        are non-retryable only when they classify as context overflow
        (``is_context_overflow_error``); other validation errors carry no retry
        hint. Overflow errors also carry ``response_body`` so
        retry and compaction policy can classify them.
        """
        throttling = event.get("throttlingException")
        if isinstance(throttling, dict):
            message = str(throttling.get("message", "") or "Bedrock throttling")
            return ProviderRateLimitError(
                message,
                provider=self.name,
                status_code=429,
                response_body=message[:2000],
                is_retryable=not _is_daily_token_quota(message),
            )

        for key in (
            "internalServerException",
            "serviceUnavailableException",
            "modelStreamErrorException",
        ):
            payload = event.get(key)
            if isinstance(payload, dict):
                message = str(payload.get("message", "") or f"Bedrock {key}")
                return ProviderResponseError(
                    message,
                    provider=self.name,
                    response_body=message[:2000],
                    is_retryable=True,
                )

        validation = event.get("validationException")
        if isinstance(validation, dict):
            message = str(validation.get("message", "") or "Bedrock validation error")
            overflow = is_context_overflow_error(RuntimeError(message))
            return ProviderResponseError(
                message,
                provider=self.name,
                response_body=message[:2000],
                is_retryable=False if overflow else None,
            )

        return None

    @staticmethod
    def _map_finish_reason(stop_reason: str) -> str:
        """Map Bedrock ``stopReason`` to harness finish reasons."""
        if stop_reason in ("end_turn", "stop_sequence"):
            return "stop"
        if stop_reason == "tool_use":
            return "tool_calls"
        if stop_reason == "max_tokens":
            return "length"
        if stop_reason in ("content_filtered", "guardrail_intervened"):
            return "content_filter"
        return "unknown"

    @staticmethod
    def _map_usage(raw_usage: object) -> Usage | None:
        """Map Bedrock usage metadata to harness :class:`Usage`.

        ``inputTokens`` is the inclusive total (cache subsets included),
        so cache counts are never added on top (OpenCode totalTokens
        policy: honor the provider total, else input+output).
        """
        if not isinstance(raw_usage, dict):
            return None
        prompt_tokens = int(raw_usage.get("inputTokens", 0) or 0)
        completion_tokens = int(raw_usage.get("outputTokens", 0) or 0)
        reported_total = raw_usage.get("totalTokens")
        total_tokens = (
            int(reported_total)
            if reported_total is not None
            else prompt_tokens + completion_tokens
        )
        return Usage(
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            total_tokens=total_tokens,
        )

    def _map_client_error(self, exc: ClientError) -> ProviderError:
        """Map ``botocore`` ``ClientError`` to harness provider errors."""
        response = exc.response or {}
        error = response.get("Error", {})
        code = str(error.get("Code", "") or "")
        message = str(error.get("Message", "") or str(exc))
        status = response.get("ResponseMetadata", {}).get("HTTPStatusCode")

        auth_codes = {
            "AccessDeniedException",
            "ExpiredTokenException",
            "InvalidSignatureException",
            "UnauthorizedException",
            "UnrecognizedClientException",
            "InvalidClientTokenId",
            "SignatureDoesNotMatch",
        }
        if code in auth_codes or status in (401, 403):
            return ProviderAuthError(
                f"{AUTH_SETTINGS_MESSAGE} ({code or status}): {message}",
                provider=self.name,
                status_code=status,
                response_body=message[:2000],
                is_retryable=False,
            )

        if code == "ThrottlingException" or status == 429:
            return ProviderRateLimitError(
                message,
                provider=self.name,
                status_code=status or 429,
                response_body=message[:2000],
                is_retryable=not _is_daily_token_quota(message),
            )

        if code == "ValidationException":
            overflow = is_context_overflow_error(RuntimeError(message))
            return ProviderResponseError(
                message,
                provider=self.name,
                status_code=status,
                response_body=message[:2000],
                is_retryable=False if overflow else None,
            )

        if code in ("InternalServerException", "ServiceUnavailableException"):
            return ProviderResponseError(
                message,
                provider=self.name,
                status_code=status,
                response_body=message[:2000],
                is_retryable=True,
            )

        return ProviderResponseError(
            message,
            provider=self.name,
            status_code=status,
            response_body=message[:2000],
        )


def _tool_started(
    block_start: object, active_tools: dict[int, _ToolCallState]
) -> Delta | None:
    """Open a tool call at its block start.

    Tool placement is the block START, not the stop. Text blocks may stream
    before the input JSON is complete; emitting only on stop moves the tool
    past that text in the persisted timeline.
    """
    if not isinstance(block_start, dict):
        return None
    start = block_start.get("start")
    tool_use = start.get("toolUse") if isinstance(start, dict) else None
    if not isinstance(tool_use, dict):
        return None
    index = int(block_start.get("contentBlockIndex", 0))
    state = _ToolCallState(
        str(tool_use.get("toolUseId", "") or ""),
        str(tool_use.get("name", "") or ""),
        index,
    )
    active_tools[index] = state
    return Delta(
        tool_calls=(
            {
                "index": index,
                "id": state.tool_use_id,
                "name": state.name,
                "arguments": "",
            },
        )
    )


def _block_deltas(
    block_delta: object, active_tools: dict[int, _ToolCallState]
) -> list[Delta]:
    """Return text/reasoning deltas; tool input fragments accumulate."""
    if not isinstance(block_delta, dict):
        return []
    payload = block_delta.get("delta")
    if not isinstance(payload, dict):
        return []
    deltas: list[Delta] = []
    text = payload.get("text")
    if isinstance(text, str) and text:
        deltas.append(Delta(text=text))
    reasoning = payload.get("reasoningContent")
    reasoning_text = reasoning.get("text") if isinstance(reasoning, dict) else None
    if isinstance(reasoning_text, str) and reasoning_text:
        deltas.append(Delta(reasoning=reasoning_text))
    tool_delta = payload.get("toolUse")
    if isinstance(tool_delta, dict):
        state = active_tools.get(int(block_delta.get("contentBlockIndex", 0)))
        fragment = tool_delta.get("input")
        if state is not None and isinstance(fragment, str):
            state.append_input(fragment)
    return deltas


def _tool_finished(
    block_stop: object, active_tools: dict[int, _ToolCallState]
) -> Delta | None:
    """Close a tool call; only the input remains (id/name went at its start)."""
    if not isinstance(block_stop, dict):
        return None
    state = active_tools.pop(int(block_stop.get("contentBlockIndex", 0)), None)
    if state is None:
        return None
    return Delta(
        tool_calls=({"index": state.index, "arguments": "".join(state.input_parts)},)
    )
