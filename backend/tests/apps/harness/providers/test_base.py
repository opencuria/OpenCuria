"""Tests for the provider adapter contract types and errors."""

from __future__ import annotations

from apps.harness.providers.base import (
    DEFAULT_CHUNK_TIMEOUT_SECONDS,
    DEFAULT_HEADER_TIMEOUT_SECONDS,
    ChatOptions,
    ProviderAuthError,
    ProviderHeaderTimeoutError,
    ProviderHttpError,
    ProviderStreamTimeoutError,
    ProviderTimeoutError,
    Usage,
)


def test_usage_merge_adds_tokens_and_cost() -> None:
    merged = Usage(1, 2, 3, 0.25).merge(Usage(10, 20, 30, 0.5))
    assert merged == Usage(11, 22, 33, 0.75)
    assert Usage().merge(Usage()) == Usage()


def test_http_errors_keep_their_response_context() -> None:
    headers = {"retry-after": "3"}
    error = ProviderAuthError(
        "denied",
        provider="openrouter",
        status_code=401,
        response_headers=headers,
        response_body="{}",
        is_retryable=False,
    )
    headers["retry-after"] = "changed"
    assert str(error) == "denied"
    assert error.provider == "openrouter"
    assert (error.status_code, error.response_body, error.is_retryable) == (
        401,
        "{}",
        False,
    )
    assert error.response_headers == {"retry-after": "3"}


def test_http_errors_default_to_an_unknown_context() -> None:
    error = ProviderHttpError("x")
    assert (error.provider, error.status_code, error.response_body) == ("", None, "")
    assert error.response_headers == {}
    assert error.is_retryable is None


def test_timeouts_describe_their_phase() -> None:
    header = ProviderHeaderTimeoutError(provider="p", timeout_seconds=1.5)
    assert str(header) == "Provider response headers timed out after 1500ms"
    assert header.timeout_seconds == 1.5
    assert isinstance(header, ProviderTimeoutError)
    assert str(ProviderHeaderTimeoutError("custom")) == "custom"
    assert str(ProviderStreamTimeoutError()) == "SSE read timed out"
    assert str(ProviderStreamTimeoutError("idle", provider="p")) == "idle"


def test_chat_options_default_to_the_opencode_timeouts() -> None:
    options = ChatOptions()
    assert options.header_timeout_seconds == DEFAULT_HEADER_TIMEOUT_SECONDS == 300
    assert options.chunk_timeout_seconds == DEFAULT_CHUNK_TIMEOUT_SECONDS == 300
    assert options.timeout_seconds is None
