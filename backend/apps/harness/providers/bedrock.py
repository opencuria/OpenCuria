"""
Amazon Bedrock provider adapter (Converse Stream API).
"""

from __future__ import annotations

import asyncio
import re
import time
from collections.abc import AsyncIterator
from typing import Any

import aioboto3
import structlog
from botocore import UNSIGNED
from botocore.config import Config
from botocore.exceptions import ClientError

from . import _streaming
from ._transport import map_os_transport_error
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
from .bedrock_converse import DEFAULT_REGION, build_converse_body
from .context_errors import is_context_overflow_error

log = structlog.get_logger(__name__)

AUTH_SETTINGS_MESSAGE = "Check Bedrock credentials in organization settings."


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


class BedrockAdapter(ProviderAdapter):
    """LLM provider adapter for Amazon Bedrock Converse Stream."""

    name = "amazon-bedrock"

    def __init__(
        self,
        credentials: dict[str, Any],
        region: str = DEFAULT_REGION,
        endpoint_url: str | None = None,
        session: Any | None = None,
    ) -> None:
        """Create an adapter.

        Args:
            credentials: Either SigV4 keys
                (``access_key_id``, ``secret_access_key``, optional
                ``session_token``) or ``bearer_token`` for API-key auth.
            region: AWS region for the Bedrock runtime endpoint.
            endpoint_url: Optional custom Bedrock endpoint override.
            session: Optional ``aioboto3.Session`` (mainly for tests).
        """
        self._credentials = dict(credentials)
        self._region = region or DEFAULT_REGION
        self._endpoint_url = endpoint_url
        self._session = session
        self._bearer_token = str(self._credentials.get("bearer_token", "") or "")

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
        options = opts or ChatOptions()
        body = build_converse_body(
            model, messages, tools, options, region=self._region, provider=self.name
        )
        logger = log.bind(provider=self.name, model=body["modelId"])
        deadline = _streaming.stream_deadline(options)
        session = self._session or aioboto3.Session()

        try:
            async with session.client(**self._client_kwargs()) as client:
                if self._bearer_token:
                    self._register_bearer_auth(client, self._bearer_token)
                header_timeout = _streaming.effective_timeout(
                    options.header_timeout_seconds, deadline
                )
                try:
                    if header_timeout is None:
                        response = await client.converse_stream(**body)
                    else:
                        response = await asyncio.wait_for(
                            client.converse_stream(**body),
                            timeout=header_timeout,
                        )
                except TimeoutError as exc:
                    raise ProviderTimeoutError(
                        "Bedrock request timed out waiting for stream",
                        provider=self.name,
                    ) from exc

                stream = response.get("stream")
                if stream is None:
                    raise ProviderResponseError(
                        "Bedrock converse_stream returned no stream",
                        provider=self.name,
                    )

                async for delta in self._parse_stream(
                    stream,
                    chunk_timeout=options.chunk_timeout_seconds,
                    deadline=deadline,
                    total_timeout=options.timeout_seconds,
                ):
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
        except ClientError as exc:
            logger.warning("provider_client_error")
            raise self._map_client_error(exc) from exc
        except Exception as exc:
            logger.warning("provider_unexpected_error")
            mapped = map_os_transport_error(exc, provider=self.name, label="Bedrock")
            if mapped is not None:
                raise mapped from exc
            raise ProviderResponseError(
                f"Bedrock request failed: {exc}",
                provider=self.name,
            ) from exc

    def _client_kwargs(self) -> dict[str, Any]:
        """Build ``aioboto3`` client kwargs for ``bedrock-runtime``."""
        kwargs: dict[str, Any] = {
            "service_name": "bedrock-runtime",
            "region_name": self._region,
        }
        if self._endpoint_url:
            kwargs["endpoint_url"] = self._endpoint_url

        if self._bearer_token:
            # Bearer auth: use UNSIGNED so botocore skips SigV4; a before-sign
            # handler injects ``Authorization: Bearer <token>`` instead.
            kwargs["aws_access_key_id"] = "unused"
            kwargs["aws_secret_access_key"] = "unused"
            kwargs["config"] = Config(signature_version=UNSIGNED)
            return kwargs

        access_key = str(self._credentials.get("access_key_id", "") or "")
        secret_key = str(self._credentials.get("secret_access_key", "") or "")
        if not access_key or not secret_key:
            raise ProviderAuthError(
                AUTH_SETTINGS_MESSAGE,
                provider=self.name,
                is_retryable=False,
            )
        kwargs["aws_access_key_id"] = access_key
        kwargs["aws_secret_access_key"] = secret_key
        session_token = self._credentials.get("session_token")
        if session_token:
            kwargs["aws_session_token"] = str(session_token)
        return kwargs

    @staticmethod
    def _register_bearer_auth(client: Any, bearer_token: str) -> None:
        """Register a before-sign hook that injects Bedrock bearer auth.

        Bedrock API keys use ``Authorization: Bearer …`` instead of SigV4.
        ``Config(signature_version=UNSIGNED)`` prevents the SigV4 signer from
        running; this handler sets the bearer header on the unsigned request.
        """

        def _inject_bearer(request: Any, **kwargs: Any) -> None:
            request.headers["Authorization"] = f"Bearer {bearer_token}"

        client.meta.events.register_first(
            "before-sign.bedrock-runtime.ConverseStream",
            _inject_bearer,
        )

    async def _parse_stream(
        self,
        stream: Any,
        *,
        chunk_timeout: float | None,
        deadline: float | None,
        total_timeout: float | None,
    ) -> AsyncIterator[Delta]:
        """Parse Converse Stream events into harness deltas."""
        active_tools: dict[int, _ToolCallState] = {}
        pending_finish: str | None = None
        pending_usage: Usage | None = None
        has_tool_calls = False
        # aiobotocore AioEventStream is an async iterable whose __anext__
        # is an async generator (yield). anext(stream) therefore returns
        # that generator, which cannot be awaited. aiter() is what
        # ``async for`` uses and yields a real async iterator.
        iterator = aiter(stream)

        while True:
            timeout = _streaming.effective_timeout(chunk_timeout, deadline)
            try:
                if timeout is None:
                    event = await anext(iterator)
                else:
                    event = await asyncio.wait_for(anext(iterator), timeout=timeout)
            except StopAsyncIteration:
                if pending_finish is not None or pending_usage is not None:
                    # OpenCode onHalt parity (bedrock-converse.ts:622-623):
                    # pending "stop" with tool calls observed becomes
                    # "tool_calls" so the runner dispatches tools.
                    reason = pending_finish or "stop"
                    if reason == "stop" and has_tool_calls:
                        reason = "tool_calls"
                    yield Delta(
                        usage=pending_usage,
                        finish_reason=reason,
                    )
                return
            except TimeoutError as exc:
                if deadline is not None and (deadline - time.monotonic()) <= 0:
                    total = _streaming.positive_timeout(total_timeout) or 0.0
                    raise ProviderTimeoutError(
                        f"Bedrock request timed out after {int(total * 1000)}ms",
                        provider=self.name,
                    ) from exc
                raise ProviderTimeoutError(
                    "Bedrock stream idle timeout",
                    provider=self.name,
                ) from exc

            for delta in self._event_to_deltas(event, active_tools):
                if delta.tool_calls:
                    has_tool_calls = True
                yield delta

            stream_error = self._stream_error_from_event(event)
            if stream_error is not None:
                raise stream_error

            stop = event.get("messageStop")
            if isinstance(stop, dict):
                pending_finish = self._map_finish_reason(
                    str(stop.get("stopReason", "") or "")
                )

            metadata = event.get("metadata")
            if isinstance(metadata, dict):
                pending_usage = self._map_usage(metadata.get("usage"))

        # pragma: no cover -- loop exits via StopAsyncIteration

    def _event_to_deltas(
        self,
        event: dict[str, Any],
        active_tools: dict[int, _ToolCallState],
    ) -> list[Delta]:
        """Map one Converse stream event to zero or more deltas."""
        deltas: list[Delta] = []

        block_start = event.get("contentBlockStart")
        if isinstance(block_start, dict):
            start = block_start.get("start")
            if isinstance(start, dict):
                tool_use = start.get("toolUse")
                if isinstance(tool_use, dict):
                    index = int(block_start.get("contentBlockIndex", 0))
                    active_tools[index] = _ToolCallState(
                        str(tool_use.get("toolUseId", "") or ""),
                        str(tool_use.get("name", "") or ""),
                        index,
                    )
                    # Tool placement is the block START, not the stop.
                    # Text blocks may stream before the input JSON is
                    # complete; emitting only on stop moves the tool past
                    # that text in the persisted timeline.
                    deltas.append(
                        Delta(
                            tool_calls=(
                                {
                                    "index": index,
                                    "id": active_tools[index].tool_use_id,
                                    "name": active_tools[index].name,
                                    "arguments": "",
                                },
                            )
                        )
                    )

        block_delta = event.get("contentBlockDelta")
        if isinstance(block_delta, dict):
            delta_payload = block_delta.get("delta")
            if isinstance(delta_payload, dict):
                text = delta_payload.get("text")
                if isinstance(text, str) and text:
                    deltas.append(Delta(text=text))

                reasoning = delta_payload.get("reasoningContent")
                if isinstance(reasoning, dict):
                    reasoning_text = reasoning.get("text")
                    if isinstance(reasoning_text, str) and reasoning_text:
                        deltas.append(Delta(reasoning=reasoning_text))

                tool_delta = delta_payload.get("toolUse")
                if isinstance(tool_delta, dict):
                    index = int(block_delta.get("contentBlockIndex", 0))
                    state = active_tools.get(index)
                    fragment = tool_delta.get("input")
                    if state is not None and isinstance(fragment, str):
                        state.append_input(fragment)

        block_stop = event.get("contentBlockStop")
        if isinstance(block_stop, dict):
            index = int(block_stop.get("contentBlockIndex", 0))
            state = active_tools.pop(index, None)
            if state is not None:
                # Only the input suffix remains: id/name were already
                # emitted at contentBlockStart to anchor the tool card.
                deltas.append(
                    Delta(
                        tool_calls=(
                            {
                                "index": state.index,
                                "arguments": "".join(state.input_parts),
                            },
                        )
                    )
                )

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
    def _map_usage(raw_usage: Any) -> Usage | None:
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
