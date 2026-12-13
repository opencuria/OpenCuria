"""Transient provider-step retries (OpenCode SessionRetry-compatible).

Retries timeouts, rate limits, 5xx, and network-like failures around a
single provider stream. Context overflow and auth errors are not retried.
"""

from __future__ import annotations

import asyncio
import email.utils
import math
import random
import re
import time

from .base import (
    ProviderAuthError,
    ProviderRateLimitError,
    ProviderResponseError,
    ProviderTimeoutError,
)
from .context_errors import is_context_overflow_error

RETRY_INITIAL_DELAY = 2.0
RETRY_BACKOFF_FACTOR = 2
RETRY_JITTER_FACTOR = 0.25
RETRY_MAX_DELAY_NO_HEADERS = 30.0
RETRY_MAX_RETRIES = 5
#: Backoff jitter source (not security relevant; the OS source avoids a
#: shared seeded generator).
_JITTER = random.SystemRandom()

#: Retry-After cap in ms, matching OpenCode ``MAX_DELAY_MS`` in executor.ts.
RETRY_MAX_DELAY = 2_147_483_647

RETRYABLE_MESSAGE_PATTERNS = (
    re.compile(r"429|500|502|503|504|524", re.I),
    re.compile(
        r"rate increased too quickly|rate limit|rate-limit|rate_limit|"
        r"too many requests",
        re.I,
    ),
    re.compile(
        r"overloaded|service unavailable|service_unavailable|"
        r"service-unavailable|internal error|internal_error|"
        r"internal server error|server error|server_error|server-error|"
        r"provider returned error|provider_returned_error|"
        r"provider-returned-error",
        re.I,
    ),
    re.compile(
        r"terminated|fetch failed|failed to fetch|network[-_\s]error|"
        r"upstream connect|connection error|connection refused|"
        r"connection lost|socket connection was closed|socket hang up|"
        r"reset before headers|getaddrinfo|enotfound|eai_again|"
        r"econnrefused|econnreset|etimedout",
        re.I,
    ),
    re.compile(
        r"^timeout$|\b(?:request|response|connection|network|stream|read) "
        r"(?:timeout|timed out|time out)\b",
        re.I,
    ),
    re.compile(
        r"try your request again|retry your request|resource exhausted|"
        r"resource_exhausted",
        re.I,
    ),
    re.compile(
        r"\btry again (?:later|in\b)|\b(?:currently|temporarily) at capacity\b",
        re.I,
    ),
)

#: Quota/billing exhaustion is never retried (Pi NON_RETRYABLE parity).
NON_RETRYABLE_MESSAGE_PATTERNS = (
    re.compile(r"insufficient_quota", re.I),
    re.compile(r"quota exceeded", re.I),
    re.compile(r"out of budget", re.I),
    re.compile(r"billing", re.I),
    re.compile(r"FreeUsageLimitError"),
    re.compile(r"GoUsageLimitError"),
    re.compile(r"Monthly usage limit reached", re.I),
    re.compile(r"available balance", re.I),
    re.compile(r"too many tokens per day", re.I),
    re.compile(r"tokens per day", re.I),
)


def _retry_after_delay_ms(headers: dict[str, str]) -> float | None:
    """Parse Retry-After headers to a delay in ms, capped at RETRY_MAX_DELAY."""
    lowered = {str(name).lower(): value for name, value in headers.items()}
    from_ms = _parse_retry_after_ms(lowered.get("retry-after-ms"))
    if from_ms is not None:
        return from_ms
    raw = lowered.get("retry-after")
    if raw in (None, ""):
        return None
    return _parse_retry_after(str(raw).strip())


def _capped_delay_ms(delay_ms: float) -> float:
    return min(max(0.0, delay_ms), float(RETRY_MAX_DELAY))


def _parse_retry_after_ms(raw: str | None) -> float | None:
    """Parse ``retry-after-ms``; None when absent or not a finite number."""
    if raw in (None, ""):
        return None
    try:
        value = float(str(raw))
    except (TypeError, ValueError):
        return None
    return _capped_delay_ms(value) if math.isfinite(value) else None


def _parse_retry_after(text: str) -> float | None:
    """Parse ``retry-after`` seconds or an HTTP-date into a delay in ms."""
    try:
        seconds = float(text)
    except ValueError:
        seconds = float("nan")
    if math.isfinite(seconds):
        return _capped_delay_ms(seconds * 1000.0)
    try:
        parsed = email.utils.parsedate_to_datetime(text)
    except (TypeError, ValueError, IndexError):
        return None
    timestamp = parsed.timestamp()
    if math.isnan(timestamp):
        return None
    return _capped_delay_ms((timestamp - time.time()) * 1000.0)


def retry_delay(
    attempt: int,
    random_value: float | None = None,
    error: BaseException | None = None,
) -> float:
    """Return backoff delay in seconds for a 1-based retry *attempt*.

    When *error* carries ``response_headers`` with ``retry-after-ms`` or
    ``retry-after`` (seconds or HTTP-date, OpenCode/Pi parity), the parsed
    server delay is honored and capped at ``RETRY_MAX_DELAY``. Otherwise
    falls back to exponential backoff from 2s with 25% jitter, cap 30s.
    """
    headers = getattr(error, "response_headers", None) if error is not None else None
    if isinstance(headers, dict) and headers:
        parsed_ms = _retry_after_delay_ms(headers)
        if parsed_ms is not None:
            return parsed_ms / 1000.0
    jitter = _JITTER.random() if random_value is None else random_value
    base_ms = RETRY_INITIAL_DELAY * 1000 * (RETRY_BACKOFF_FACTOR ** (attempt - 1))
    delay_ms = math.ceil(base_ms + base_ms * RETRY_JITTER_FACTOR * jitter)
    return min(delay_ms, RETRY_MAX_DELAY_NO_HEADERS * 1000) / 1000.0


def matches_retryable_message(value: str) -> bool:
    """Return True when *value* matches a transient provider-error pattern."""
    return any(pattern.search(value) for pattern in RETRYABLE_MESSAGE_PATTERNS)


def matches_non_retryable_message(value: str) -> bool:
    """Return True when *value* signals quota/billing exhaustion."""
    return any(pattern.search(value) for pattern in NON_RETRYABLE_MESSAGE_PATTERNS)


def _error_text(exc: BaseException) -> str:
    """Combine message and response body for error classification."""
    parts = [str(exc)]
    body = getattr(exc, "response_body", "")
    if isinstance(body, str) and body:
        parts.append(body)
    return "\n".join(parts)


def _should_retry_hint(exc: BaseException) -> bool | None:
    """Return the provider ``x-should-retry`` hint, if present (Pi parity)."""
    headers = getattr(exc, "response_headers", None)
    if not isinstance(headers, dict):
        return None
    lowered = {str(name).lower(): value for name, value in headers.items()}
    hint = str(lowered.get("x-should-retry", "")).strip().lower()
    if hint == "true":
        return True
    if hint == "false":
        return False
    return None


def is_retryable_provider_error(exc: BaseException) -> bool:
    """Return True when *exc* should be retried at the provider step."""
    if isinstance(exc, (asyncio.CancelledError, GeneratorExit)):
        return False
    text = _error_text(exc)
    decided = _decided_by_kind(exc, text)
    if decided is not None:
        return decided
    return _decided_by_hints(exc, text)


def _decided_by_kind(exc: BaseException, text: str) -> bool | None:
    """Decide by quota wording and error type; None leaves it to the hints."""
    if matches_non_retryable_message(text) or isinstance(exc, ProviderAuthError):
        return False
    if isinstance(exc, ProviderTimeoutError):
        return True
    if isinstance(exc, ProviderRateLimitError):
        return _rate_limit_retryable(exc)
    # Overflow wins over the ``x-should-retry`` header hint: a provider error
    # that classifies as context overflow is never retried.
    if is_context_overflow_error(exc):
        return False
    return None


def _rate_limit_retryable(exc: ProviderRateLimitError) -> bool:
    """Retry rate limits unless the adapter or the provider's hint says no.

    Rate-limit types are never overflow; daily token caps are already
    excluded by :func:`matches_non_retryable_message`.
    """
    if exc.is_retryable is False:
        return False
    hint = _should_retry_hint(exc)
    return hint if hint is not None else True


def _decided_by_hints(exc: BaseException, text: str) -> bool:
    """Decide by the provider hint, the adapter flag, 5xx and the wording."""
    hint = _should_retry_hint(exc)
    if hint is not None:
        return hint
    if getattr(exc, "is_retryable", None) is True:
        return True
    if (
        isinstance(exc, ProviderResponseError)
        and exc.status_code is not None
        and exc.status_code >= 500
    ):
        return True
    return matches_retryable_message(text)
