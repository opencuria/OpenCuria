"""Tests for OpenCode-parity HTTP/OS transport error mapping."""

from __future__ import annotations

import httpx
import pytest

from apps.harness.providers._transport import (
    ErrorResponse,
    map_httpx_error,
    map_os_transport_error,
    status_error,
)
from apps.harness.providers.base import (
    ProviderAuthError,
    ProviderResponseError,
    ProviderTimeoutError,
)
from apps.harness.providers.retry import is_retryable_provider_error


def test_empty_read_error_is_connection_reset() -> None:
    """Blank httpx.ReadError becomes OpenCode's ECONNRESET message."""
    error = map_httpx_error(
        httpx.ReadError(""),
        provider="openrouter",
        label="OpenRouter",
    )
    assert isinstance(error, ProviderResponseError)
    assert str(error) == "Connection reset by server"
    assert error.is_retryable is True
    assert is_retryable_provider_error(error)


def test_connect_error_keeps_detail_and_is_retryable() -> None:
    """Non-empty ConnectError keeps the detail and stays retryable."""
    error = map_httpx_error(
        httpx.ConnectError("connect ECONNREFUSED 127.0.0.1:443"),
        provider="openrouter",
        label="OpenRouter",
    )
    assert isinstance(error, ProviderResponseError)
    assert "ECONNREFUSED" in str(error)
    assert str(error).startswith("OpenRouter request failed:")
    assert error.is_retryable is True
    assert is_retryable_provider_error(error)


def test_timeout_exception_stays_timeout_error() -> None:
    """httpx timeouts stay ProviderTimeoutError with the existing message."""
    error = map_httpx_error(
        httpx.ReadTimeout("timed out"),
        provider="openrouter",
        label="OpenRouter",
    )
    assert isinstance(error, ProviderTimeoutError)
    assert str(error) == "OpenRouter request timed out"
    assert is_retryable_provider_error(error)


def test_os_connection_reset_is_retryable() -> None:
    """Bedrock-style ConnectionResetError maps like ECONNRESET."""
    error = map_os_transport_error(
        ConnectionResetError(),
        provider="amazon-bedrock",
        label="Bedrock",
    )
    assert error is not None
    assert str(error) == "Connection reset by server"
    assert error.is_retryable is True
    assert is_retryable_provider_error(error)


def test_http_status_error_does_not_force_retry() -> None:
    """Leaked HTTPStatusError keeps the status and is not auto-retryable."""
    request = httpx.Request("POST", "https://example.test")
    response = httpx.Response(400, request=request)
    error = map_httpx_error(
        httpx.HTTPStatusError("bad request", request=request, response=response),
        provider="openrouter",
        label="OpenRouter",
    )
    assert isinstance(error, ProviderResponseError)
    assert error.status_code == 400
    assert error.is_retryable is None
    assert not is_retryable_provider_error(error)


@pytest.mark.parametrize(
    ("body", "shown"),
    [
        ('{"error": {"message": "Incorrect API key provided."}}', "Incorrect API key"),
        ('{"error": "invalid_api_key"}', "invalid_api_key"),
        ('{"detail": "Not authenticated"}', "Not authenticated"),
        ("<html>Unauthorized</html>", "<html>Unauthorized</html>"),
    ],
)
def test_status_error_shows_the_providers_message_not_raw_json(body, shown) -> None:
    """Users read the provider's own reason; classifiers keep the raw body."""
    error = status_error(
        ErrorResponse(401, {}, body), provider="openai", label="OpenAI-compatible"
    )

    assert isinstance(error, ProviderAuthError)
    assert str(error).startswith(f"OpenAI-compatible auth failed (401): {shown}")
    assert "{" not in str(error)
    assert error.response_body == body
