"""Map HTTP/OS transport failures to harness provider errors.

OpenCode ``MessageV2.fromError`` parity: ECONNRESET, fetch/stream drops,
and zlib decompression failures become retryable API errors with a
non-empty message. Empty httpx messages (``ReadError``) must not stay
blank or the SessionRetry classifier cannot see them.
"""

from __future__ import annotations

import json
from collections.abc import AsyncGenerator, AsyncIterator
from dataclasses import dataclass

import httpx
from structlog.typing import FilteringBoundLogger

from ._streaming import StreamContext
from .base import (
    Delta,
    ProviderAuthError,
    ProviderError,
    ProviderHttpError,
    ProviderRateLimitError,
    ProviderResponseError,
    ProviderTimeoutError,
)
from .context_errors import is_context_overflow_error
from .egress import read_error_text

#: Cap for the enriched ``response_body`` stored on provider errors.
RESPONSE_BODY_MAX_CHARS = 2000

#: OS-level drops Bedrock (and similar SDKs) surface instead of httpx.
_OS_TRANSPORT_ERRORS = (ConnectionError, BrokenPipeError, ConnectionResetError)


@dataclass(frozen=True)
class ErrorResponse:
    """Status, headers (lowercased names) and bounded body of an HTTP error."""

    status: int
    headers: dict[str, str]
    body: str


def response_headers(response: httpx.Response) -> dict[str, str]:
    """Return response headers with lowercased names and str values."""
    try:
        return {name.lower(): str(value) for name, value in response.headers.items()}
    except UnicodeDecodeError:
        return {}


def error_body_message(body: str) -> str:
    """Return the provider's own message from a JSON error body or an excerpt.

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


#: Error classes and message wording of the classified HTTP statuses.
_STATUS_ERRORS: dict[int, tuple[type[ProviderHttpError], str]] = {
    401: (ProviderAuthError, "auth failed"),
    403: (ProviderAuthError, "auth failed"),
    429: (ProviderRateLimitError, "rate limit"),
}


def status_error(
    error: ErrorResponse,
    *,
    provider: str,
    label: str,
    is_retryable: bool | None = None,
) -> ProviderError:
    """Map an HTTP error status to an auth, rate-limit or response error.

    The message carries the provider's own error text; classifiers also read
    the raw ``response_body``.
    """
    error_class, wording = _STATUS_ERRORS.get(
        error.status, (ProviderResponseError, "error")
    )
    return error_class(
        f"{label} {wording} ({error.status}): {error_body_message(error.body)}",
        provider=provider,
        status_code=error.status,
        response_headers=error.headers,
        response_body=error.body,
        is_retryable=is_retryable,
    )


async def read_error_response(response: httpx.Response) -> ErrorResponse:
    """Return the status, headers and bounded body of an HTTP error response."""
    headers = response_headers(response)
    body = await read_error_text(response, RESPONSE_BODY_MAX_CHARS)
    return ErrorResponse(response.status_code, headers, body)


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
        status = exc.response.status_code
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


def stream_failure(
    code: str, message: str, *, provider: str, fallback: str
) -> ProviderResponseError:
    """Return the error of a failed stream event, worded ``"code: message"``.

    ``context_length_exceeded`` (or any overflow text per
    :func:`is_context_overflow_error`) is non-retryable; the message and
    ``response_body`` both carry the text so compaction detection finds it.
    """
    text = f"{code}: {message}" if code and message else message or code or fallback
    overflow = code == "context_length_exceeded" or is_context_overflow_error(
        RuntimeError(text)
    )
    return ProviderResponseError(
        text,
        provider=provider,
        response_body=text[:RESPONSE_BODY_MAX_CHARS],
        is_retryable=False if overflow else None,
    )


#: Log events of the provider failures a stream re-raises.
_FAILURE_EVENTS: tuple[tuple[type[ProviderError], str], ...] = (
    (ProviderAuthError, "provider_auth_error"),
    (ProviderRateLimitError, "provider_rate_limit_error"),
    (ProviderTimeoutError, "provider_timeout"),
    (ProviderResponseError, "provider_response_error"),
)


def log_failure(exc: ProviderError, logger: FilteringBoundLogger) -> None:
    """Log a provider failure a stream re-raises (by its error kind)."""
    event = next(
        (name for kind, name in _FAILURE_EVENTS if isinstance(exc, kind)), None
    )
    if event is not None:
        logger.warning(event)


async def guard_stream(
    deltas: AsyncIterator[Delta], context: StreamContext, logger: FilteringBoundLogger
) -> AsyncGenerator[Delta, None]:
    """Relay *deltas*, logging provider failures and mapping httpx errors."""
    try:
        async for delta in deltas:
            yield delta
    except ProviderError as exc:
        log_failure(exc, logger)
        raise
    except httpx.HTTPError as exc:
        mapped = map_httpx_error(exc, provider=context.provider, label=context.label)
        if isinstance(mapped, ProviderTimeoutError):
            logger.warning("provider_timeout")
        else:
            logger.warning("provider_http_error")
        raise mapped from exc
