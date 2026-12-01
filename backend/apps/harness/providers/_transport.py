"""Map HTTP/OS transport failures to harness provider errors.

OpenCode ``MessageV2.fromError`` parity: ECONNRESET, fetch/stream drops,
and zlib decompression failures become retryable API errors with a
non-empty message. Empty httpx messages (``ReadError``) must not stay
blank or the SessionRetry classifier cannot see them.
"""

from __future__ import annotations

import json

import httpx

from .base import (
    ProviderAuthError,
    ProviderError,
    ProviderRateLimitError,
    ProviderResponseError,
    ProviderTimeoutError,
)
from .egress import read_error_text

#: Cap for the enriched ``response_body`` stored on provider errors.
RESPONSE_BODY_MAX_CHARS = 2000

#: OS-level drops Bedrock (and similar SDKs) surface instead of httpx.
_OS_TRANSPORT_ERRORS = (ConnectionError, BrokenPipeError, ConnectionResetError)


def response_headers(response: httpx.Response) -> dict[str, str]:
    """Return response headers with lowercased names and str values."""
    headers: dict[str, str] = {}
    try:
        for name, value in response.headers.items():
            headers[name.lower()] = str(value)
    except Exception:
        return {}
    return headers


def error_body_message(body: str) -> str:
    """The provider's own message from a JSON error body, else a body excerpt.

    Covers ``{"error": {"message": ...}}``, ``{"error": "..."}`` and top-level
    ``message``/``detail``; users see this instead of raw JSON.
    """
    try:
        data = json.loads(body)
    except ValueError:
        return body[:500]
    if isinstance(data, dict):
        for candidate in (data.get("error"), data):
            if isinstance(candidate, str) and candidate.strip():
                return candidate.strip()[:500]
            if isinstance(candidate, dict):
                message = candidate.get("message") or candidate.get("detail")
                if isinstance(message, str) and message.strip():
                    return message.strip()[:500]
    return body[:500]


def status_error(
    status: int,
    headers: dict[str, str],
    body: str,
    *,
    provider: str,
    label: str,
    is_retryable: bool | None = None,
) -> ProviderError:
    """Map an HTTP error status to an auth, rate-limit or response error.

    The message carries the provider's own error text; classifiers also read
    the raw ``response_body``.
    """
    excerpt = error_body_message(body)
    if status in (401, 403):
        return ProviderAuthError(
            f"{label} auth failed ({status}): {excerpt}",
            provider=provider,
            status_code=status,
            response_headers=headers,
            response_body=body,
            is_retryable=is_retryable,
        )
    if status == 429:
        return ProviderRateLimitError(
            f"{label} rate limit ({status}): {excerpt}",
            provider=provider,
            status_code=status,
            response_headers=headers,
            response_body=body,
            is_retryable=is_retryable,
        )
    return ProviderResponseError(
        f"{label} error ({status}): {excerpt}",
        provider=provider,
        status_code=status,
        response_headers=headers,
        response_body=body,
        is_retryable=is_retryable,
    )


async def read_error_body(response: httpx.Response) -> tuple[dict[str, str], str]:
    """Return the headers and bounded body of an HTTP error response."""
    headers = response_headers(response)
    return headers, await read_error_text(response, RESPONSE_BODY_MAX_CHARS)


def map_httpx_error(
    exc: httpx.HTTPError,
    *,
    provider: str,
    label: str,
) -> ProviderError:
    """Map an httpx failure to a harness provider error.

    Args:
        exc: Transport, timeout, or HTTP-status failure from httpx.
        provider: Adapter name stored on the raised error (e.g. ``openrouter``).
        label: Human provider label used in messages (e.g. ``OpenRouter``).

    Returns:
        A timeout or response error ready to raise. Transport and
        decompression failures set ``is_retryable=True``.
    """
    if isinstance(exc, httpx.TimeoutException):
        return ProviderTimeoutError(
            f"{label} request timed out",
            provider=provider,
        )
    if isinstance(exc, httpx.DecodingError):
        return ProviderResponseError(
            "Response decompression failed",
            provider=provider,
            is_retryable=True,
        )
    if isinstance(
        exc,
        (httpx.NetworkError, httpx.RemoteProtocolError, httpx.LocalProtocolError),
    ):
        return ProviderResponseError(
            _failed_message(
                exc,
                label,
                empty_fallback="Connection reset by server",
            ),
            provider=provider,
            is_retryable=True,
        )
    if isinstance(exc, httpx.HTTPStatusError):
        status = exc.response.status_code if exc.response is not None else None
        detail = str(exc).strip()
        if not detail:
            message = f"{label} error ({status})" if status else "Unknown error"
        else:
            message = f"{label} request failed: {detail}"
        return ProviderResponseError(
            message,
            provider=provider,
            status_code=status,
        )
    return ProviderResponseError(
        _failed_message(exc, label, empty_fallback="Unknown error"),
        provider=provider,
    )


def map_os_transport_error(
    exc: BaseException,
    *,
    provider: str,
    label: str,
) -> ProviderResponseError | None:
    """Map OS connection drops to a retryable provider error, if applicable.

    Args:
        exc: Unexpected SDK exception (Bedrock ``botocore`` path).
        provider: Adapter name stored on the raised error.
        label: Human provider label used in messages.

    Returns:
        A retryable response error for connection resets, or ``None`` when
        *exc* is not a transport drop.
    """
    if not isinstance(exc, _OS_TRANSPORT_ERRORS):
        return None
    return ProviderResponseError(
        _failed_message(exc, label, empty_fallback="Connection reset by server"),
        provider=provider,
        is_retryable=True,
    )


def _failed_message(exc: BaseException, label: str, *, empty_fallback: str) -> str:
    """Return ``{label} request failed: …`` or *empty_fallback* when blank."""
    detail = str(exc).strip()
    if not detail:
        return empty_fallback
    return f"{label} request failed: {detail}"
