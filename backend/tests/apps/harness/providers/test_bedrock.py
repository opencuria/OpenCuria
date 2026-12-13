"""Tests for the Amazon Bedrock provider adapter (mocked Converse Stream)."""

from __future__ import annotations

from collections.abc import AsyncGenerator, AsyncIterator
from typing import Any
from unittest.mock import MagicMock

import pytest
from botocore import UNSIGNED
from botocore.exceptions import ClientError

from apps.harness.providers.base import (
    LLMMessage,
    ProviderAuthError,
    ProviderRateLimitError,
    ProviderResponseError,
)
from apps.harness.providers.bedrock import (
    AUTH_SETTINGS_MESSAGE,
    BedrockAdapter,
    ClientOptions,
    open_bedrock_client,
)


class _MockStream:
    """Async iterator over Converse stream events."""

    def __init__(self, events: list[dict[str, Any]]) -> None:
        self._events = list(events)

    def __aiter__(self) -> AsyncIterator[dict[str, Any]]:
        return self

    async def __anext__(self) -> dict[str, Any]:
        if not self._events:
            raise StopAsyncIteration
        return self._events.pop(0)


class _AioEventStreamLike:
    """Mirrors aiobotocore AioEventStream's broken async-iterator protocol.

    ``__anext__`` is an async generator (uses ``yield``). ``async for`` works
    because it calls ``__aiter__``; ``anext(stream)`` does not.
    """

    def __init__(self, events: list[dict[str, Any]]) -> None:
        self._events = list(events)

    def __aiter__(self) -> AsyncGenerator[dict[str, Any], None]:
        return self.__anext__()

    async def __anext__(self) -> AsyncGenerator[dict[str, Any], None]:
        for event in self._events:
            yield event


class _MockBedrockClient:
    """Minimal bedrock-runtime client stub."""

    def __init__(
        self,
        events: list[dict[str, Any]],
        *,
        error: Exception | None = None,
        capture: dict[str, Any] | None = None,
        stream_cls: type[_MockStream] | type[_AioEventStreamLike] = _MockStream,
    ) -> None:
        self._events = events
        self._error = error
        self._capture = capture
        self._stream_cls = stream_cls
        self.meta = MagicMock()
        self.meta.events = MagicMock()

    async def converse_stream(self, **kwargs: Any) -> dict[str, Any]:
        if self._capture is not None:
            self._capture["body"] = kwargs
        if self._error is not None:
            raise self._error
        return {"stream": self._stream_cls(self._events)}


class _MockClientContext:
    """Async context manager returning a mock client."""

    def __init__(self, client: _MockBedrockClient) -> None:
        self._client = client

    async def __aenter__(self) -> _MockBedrockClient:
        return self._client

    async def __aexit__(self, *args: Any) -> None:
        return None


class _MockSession:
    """Client opener stub that records the options of each client."""

    def __init__(
        self,
        events: list[dict[str, Any]] | None = None,
        *,
        error: Exception | None = None,
        capture: dict[str, Any] | None = None,
        stream_cls: type[_MockStream] | type[_AioEventStreamLike] = _MockStream,
    ) -> None:
        self._events = events or []
        self._error = error
        self._capture = capture or {}
        self._stream_cls = stream_cls
        self.opened: list[ClientOptions] = []
        self.last_client: _MockBedrockClient | None = None

    def open(self, options: ClientOptions) -> _MockClientContext:
        self.opened.append(options)
        client = _MockBedrockClient(
            self._events,
            error=self._error,
            capture=self._capture,
            stream_cls=self._stream_cls,
        )
        self.last_client = client
        return _MockClientContext(client)


def _adapter(
    *,
    credentials: dict[str, Any] | None = None,
    session: _MockSession | None = None,
    region: str = "us-east-1",
) -> tuple[BedrockAdapter, dict[str, Any]]:
    capture: dict[str, Any] = {}
    creds = credentials or {
        "access_key_id": "AKIA",
        "secret_access_key": "secret",
    }
    mock_session = session or _MockSession(capture=capture)
    adapter = BedrockAdapter(
        creds,
        region=region,
        open_client=mock_session.open,
    )
    return adapter, capture


async def _collect(adapter: BedrockAdapter, **kwargs: Any) -> list[Any]:
    return [
        delta
        async for delta in adapter.chat_stream(
            kwargs.get("model", "anthropic.claude-3-5-sonnet-20241022-v2:0"),
            kwargs.get("messages", [LLMMessage(role="user", content="Hi")]),
            kwargs.get("tools", []),
            kwargs.get("opts"),
        )
    ]


async def test_chat_stream_aioeventstream_protocol_with_chunk_timeout() -> None:
    """aiobotocore-shaped streams parse under the default wait_for path."""
    events = [
        {"contentBlockDelta": {"contentBlockIndex": 0, "delta": {"text": "Hi"}}},
        {"messageStop": {"stopReason": "end_turn"}},
    ]
    adapter, _ = _adapter(session=_MockSession(events, stream_cls=_AioEventStreamLike))
    deltas = await _collect(adapter)
    assert deltas[0].text == "Hi"
    assert deltas[-1].finish_reason == "stop"


async def test_chat_stream_text_reasoning_tool_usage_finish() -> None:
    """Stream events map to text, reasoning, tool call, usage, and finish."""
    events = [
        {"contentBlockDelta": {"contentBlockIndex": 0, "delta": {"text": "Hi"}}},
        {
            "contentBlockDelta": {
                "contentBlockIndex": 1,
                "delta": {"reasoningContent": {"text": "hmm"}},
            }
        },
        {
            "contentBlockStart": {
                "contentBlockIndex": 2,
                "start": {"toolUse": {"toolUseId": "t1", "name": "bash"}},
            }
        },
        {
            "contentBlockDelta": {
                "contentBlockIndex": 2,
                "delta": {"toolUse": {"input": '{"cmd":'}},
            }
        },
        {
            "contentBlockDelta": {
                "contentBlockIndex": 2,
                "delta": {"toolUse": {"input": '"ls"}'}},
            }
        },
        {"contentBlockStop": {"contentBlockIndex": 2}},
        {"messageStop": {"stopReason": "tool_use"}},
        {
            "metadata": {
                "usage": {
                    "inputTokens": 10,
                    "outputTokens": 5,
                    "cacheReadInputTokens": 2,
                    "cacheWriteInputTokens": 1,
                }
            }
        },
    ]
    adapter, _ = _adapter(session=_MockSession(events))
    deltas = await _collect(adapter)

    assert deltas[0].text == "Hi"
    assert deltas[1].reasoning == "hmm"
    tool_fragments = [call for d in deltas for call in d.tool_calls]
    assert tool_fragments[0]["id"] == "t1"
    assert tool_fragments[0]["name"] == "bash"
    assert tool_fragments[0]["arguments"] == ""
    assert tool_fragments[1]["arguments"] == '{"cmd":"ls"}'
    finish = deltas[-1]
    assert finish.finish_reason == "tool_calls"
    assert finish.usage is not None
    assert finish.usage.prompt_tokens == 10
    assert finish.usage.completion_tokens == 5
    # inputTokens is the inclusive total: cache subsets are NOT added.
    assert finish.usage.total_tokens == 15


async def test_chat_stream_throttling_event_raises_rate_limit() -> None:
    """In-stream throttling maps to ProviderRateLimitError."""
    events = [{"throttlingException": {"message": "Slow down"}}]
    adapter, _ = _adapter(session=_MockSession(events))
    with pytest.raises(ProviderRateLimitError):
        await _collect(adapter)


async def test_chat_stream_client_error_auth() -> None:
    """ClientError auth codes map to ProviderAuthError."""
    error = ClientError(
        {
            "Error": {"Code": "ExpiredTokenException", "Message": "expired"},
            "ResponseMetadata": {"HTTPStatusCode": 403},
        },
        "ConverseStream",
    )
    adapter, _ = _adapter(session=_MockSession(error=error))
    with pytest.raises(ProviderAuthError) as exc:
        await _collect(adapter)
    assert AUTH_SETTINGS_MESSAGE in str(exc.value)


async def test_chat_stream_client_error_daily_token_quota() -> None:
    """Daily token caps stay rate-limits, are not overflow, and are not retried."""
    from apps.harness.providers.context_errors import is_context_overflow_error
    from apps.harness.providers.retry import is_retryable_provider_error

    error = ClientError(
        {
            "Error": {
                "Code": "ThrottlingException",
                "Message": "Too many tokens per day, please wait before trying again.",
            },
            "ResponseMetadata": {"HTTPStatusCode": 429},
        },
        "ConverseStream",
    )
    adapter, _ = _adapter(session=_MockSession(error=error))
    with pytest.raises(ProviderRateLimitError) as exc:
        await _collect(adapter)
    assert exc.value.is_retryable is False
    assert not is_context_overflow_error(exc.value)
    assert not is_retryable_provider_error(exc.value)


async def test_chat_stream_connection_reset_is_retryable() -> None:
    """OS connection drops map to a retryable Connection reset by server."""
    adapter, _ = _adapter(session=_MockSession(error=ConnectionResetError()))
    with pytest.raises(
        ProviderResponseError, match="Connection reset by server"
    ) as exc:
        await _collect(adapter)
    assert exc.value.is_retryable is True


async def test_chat_stream_validation_overflow_non_retryable() -> None:
    """Context overflow validation errors are non-retryable."""
    error = ClientError(
        {
            "Error": {
                "Code": "ValidationException",
                "Message": "Input is too long for requested model",
            },
            "ResponseMetadata": {"HTTPStatusCode": 400},
        },
        "ConverseStream",
    )
    adapter, _ = _adapter(session=_MockSession(error=error))
    with pytest.raises(ProviderResponseError) as exc:
        await _collect(adapter)
    assert exc.value.is_retryable is False


def test_map_finish_reason_variants() -> None:
    """Finish reason mapping covers Bedrock stop reasons."""
    assert BedrockAdapter._map_finish_reason("end_turn") == "stop"
    assert BedrockAdapter._map_finish_reason("stop_sequence") == "stop"
    assert BedrockAdapter._map_finish_reason("max_tokens") == "length"
    assert BedrockAdapter._map_finish_reason("tool_use") == "tool_calls"
    assert BedrockAdapter._map_finish_reason("content_filtered") == "content_filter"
    assert BedrockAdapter._map_finish_reason("guardrail_intervened") == "content_filter"
    assert BedrockAdapter._map_finish_reason("something_new") == "unknown"


async def test_chat_stream_reported_total_honored_without_double_count() -> None:
    """Reported totalTokens wins; cache subsets are never added on top."""
    events = [
        {"messageStop": {"stopReason": "content_filtered"}},
        {
            "metadata": {
                "usage": {
                    "inputTokens": 10,
                    "outputTokens": 5,
                    "cacheReadInputTokens": 4,
                    "cacheWriteInputTokens": 3,
                    "totalTokens": 15,
                }
            }
        },
    ]
    adapter, _ = _adapter(session=_MockSession(events))
    deltas = await _collect(adapter)
    finish = deltas[-1]
    assert finish.finish_reason == "content_filter"
    assert finish.usage is not None
    assert finish.usage.total_tokens == 15


async def test_chat_stream_stop_with_tool_calls_becomes_tool_calls() -> None:
    """Pending 'stop' + observed tool calls finishes as 'tool_calls'."""
    events = [
        {
            "contentBlockStart": {
                "contentBlockIndex": 0,
                "start": {"toolUse": {"toolUseId": "t1", "name": "bash"}},
            }
        },
        {
            "contentBlockDelta": {
                "contentBlockIndex": 0,
                "delta": {"toolUse": {"input": "{}"}},
            }
        },
        {"contentBlockStop": {"contentBlockIndex": 0}},
        {"messageStop": {"stopReason": "end_turn"}},
    ]
    adapter, _ = _adapter(session=_MockSession(events))
    deltas = await _collect(adapter)
    assert deltas[-1].finish_reason == "tool_calls"


async def test_chat_stream_parallel_tool_blocks_carry_index() -> None:
    """Two toolUse blocks (index 1/2) yield two deltas with index 1/2."""
    events = [
        {
            "contentBlockStart": {
                "contentBlockIndex": 1,
                "start": {"toolUse": {"toolUseId": "t1", "name": "bash"}},
            }
        },
        {
            "contentBlockDelta": {
                "contentBlockIndex": 1,
                "delta": {"toolUse": {"input": '{"cmd":"a"}'}},
            }
        },
        {
            "contentBlockStart": {
                "contentBlockIndex": 2,
                "start": {"toolUse": {"toolUseId": "t2", "name": "read"}},
            }
        },
        {
            "contentBlockDelta": {
                "contentBlockIndex": 2,
                "delta": {"toolUse": {"input": '{"path":"b"}'}},
            }
        },
        {"contentBlockStop": {"contentBlockIndex": 1}},
        {"contentBlockStop": {"contentBlockIndex": 2}},
        {"messageStop": {"stopReason": "tool_use"}},
    ]
    adapter, _ = _adapter(session=_MockSession(events))
    deltas = await _collect(adapter)

    tool_deltas = [d for d in deltas if d.tool_calls]
    assert len(tool_deltas) == 4
    assert [d.tool_calls[0]["index"] for d in tool_deltas] == [1, 2, 1, 2]
    assert tool_deltas[0].tool_calls[0]["id"] == "t1"
    assert tool_deltas[0].tool_calls[0]["name"] == "bash"
    assert tool_deltas[1].tool_calls[0]["id"] == "t2"
    assert tool_deltas[1].tool_calls[0]["name"] == "read"
    assert tool_deltas[2].tool_calls[0]["arguments"] == '{"cmd":"a"}'
    assert tool_deltas[3].tool_calls[0]["arguments"] == '{"path":"b"}'


async def test_chat_stream_tool_position_before_later_text() -> None:
    """Converse block start anchors a tool before any following text block."""
    events = [
        {"contentBlockDelta": {"contentBlockIndex": 0, "delta": {"text": "before"}}},
        {
            "contentBlockStart": {
                "contentBlockIndex": 1,
                "start": {"toolUse": {"toolUseId": "call", "name": "read"}},
            }
        },
        {"contentBlockDelta": {"contentBlockIndex": 2, "delta": {"text": "after"}}},
        {
            "contentBlockDelta": {
                "contentBlockIndex": 1,
                "delta": {"toolUse": {"input": "{}"}},
            }
        },
        {"contentBlockStop": {"contentBlockIndex": 1}},
        {"messageStop": {"stopReason": "tool_use"}},
    ]
    adapter, _ = _adapter(session=_MockSession(events))
    deltas = await _collect(adapter)
    observed = ["text" if d.text else "tool" for d in deltas if d.text or d.tool_calls]
    assert observed == ["text", "tool", "text", "tool"]
    assert deltas[1].tool_calls[0]["id"] == "call"
    assert deltas[3].tool_calls[0]["arguments"] == "{}"


async def test_sigv4_keys_open_a_signing_client_in_the_region() -> None:
    session = _MockSession([{"messageStop": {"stopReason": "end_turn"}}])
    adapter, _ = _adapter(
        credentials={
            "access_key_id": "AKIA",
            "secret_access_key": "secret",
            "session_token": "token",
        },
        session=session,
        region="eu-west-1",
    )

    await _collect(adapter)

    assert session.opened == [
        ClientOptions(
            region_name="eu-west-1",
            endpoint_url=None,
            aws_access_key_id="AKIA",
            aws_secret_access_key="secret",
            aws_session_token="token",
        )
    ]
    assert "secret" not in repr(session.opened[0])


async def test_a_bearer_token_opens_an_unsigned_client_at_the_endpoint() -> None:
    session = _MockSession([{"messageStop": {"stopReason": "end_turn"}}])
    adapter = BedrockAdapter(
        {"bearer_token": "br-key"},
        region="us-west-2",
        endpoint_url="https://bedrock.example",
        open_client=session.open,
    )

    await _collect(adapter)

    [options] = session.opened
    assert options.unsigned
    assert options.endpoint_url == "https://bedrock.example"
    assert options.aws_session_token is None
    assert session.last_client is not None
    session.last_client.meta.events.register_first.assert_called_once()


def test_the_aioboto3_opener_passes_every_option(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sessions = MagicMock()
    monkeypatch.setattr("apps.harness.providers.bedrock.aioboto3.Session", sessions)

    open_bedrock_client(
        ClientOptions(
            region_name="eu-west-1",
            endpoint_url=None,
            aws_access_key_id="AKIA",
            aws_secret_access_key="secret",
            aws_session_token="token",
        )
    )
    open_bedrock_client(
        ClientOptions(
            region_name="us-east-1",
            endpoint_url="https://bedrock.example",
            aws_access_key_id="unused",
            aws_secret_access_key="unused",
            unsigned=True,
        )
    )

    signed, unsigned = sessions.return_value.client.call_args_list
    assert signed.args == ("bedrock-runtime",)
    assert signed.kwargs == {
        "region_name": "eu-west-1",
        "endpoint_url": None,
        "aws_access_key_id": "AKIA",
        "aws_secret_access_key": "secret",
        "aws_session_token": "token",
        "config": None,
    }
    assert unsigned.kwargs["endpoint_url"] == "https://bedrock.example"
    assert unsigned.kwargs["config"].signature_version is UNSIGNED
