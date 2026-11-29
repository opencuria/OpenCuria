"""Tests for OpenCode-compatible transient provider retries."""

from __future__ import annotations

import email.utils
import time

import pytest

from apps.harness.providers.base import (
    ProviderAuthError,
    ProviderHeaderTimeoutError,
    ProviderRateLimitError,
    ProviderResponseError,
    ProviderStreamTimeoutError,
    ProviderTimeoutError,
)
from apps.harness.providers.retry import (
    NON_RETRYABLE_MESSAGE_PATTERNS,
    RETRY_MAX_DELAY,
    RETRY_MAX_DELAY_NO_HEADERS,
    RETRY_MAX_RETRIES,
    is_retryable_provider_error,
    retry_delay,
)


def test_retry_delay_formula_with_fixed_jitter() -> None:
    """Attempt 1 is 2s plus 25% jitter; later attempts cap at 30s."""
    assert retry_delay(1, random_value=0.0) == 2.0
    assert retry_delay(1, random_value=1.0) == 2.5
    assert retry_delay(2, random_value=0.0) == 4.0
    assert retry_delay(5, random_value=1.0) == RETRY_MAX_DELAY_NO_HEADERS
    assert RETRY_MAX_RETRIES == 5


def test_timeouts_and_rate_limits_are_retryable() -> None:
    """OpenCode treats header/stream timeouts and 429 as retryable."""
    assert is_retryable_provider_error(ProviderTimeoutError("timed out"))
    assert is_retryable_provider_error(ProviderHeaderTimeoutError(timeout_seconds=300))
    assert is_retryable_provider_error(ProviderStreamTimeoutError())
    assert is_retryable_provider_error(ProviderRateLimitError("slow down"))
    assert is_retryable_provider_error(
        ProviderResponseError("upstream", status_code=503)
    )
    assert is_retryable_provider_error(RuntimeError("connection refused"))


def test_auth_and_overflow_are_not_retryable() -> None:
    """Auth and context overflow must not consume transient retries."""
    assert not is_retryable_provider_error(ProviderAuthError("nope"))
    assert not is_retryable_provider_error(
        RuntimeError("maximum context length exceeded")
    )
    assert not is_retryable_provider_error(
        ProviderResponseError("bad request", status_code=400)
    )


def _rate_limit(message: str, **kwargs: object) -> ProviderRateLimitError:
    """Build a rate-limit error with optional response context."""
    return ProviderRateLimitError(message, **kwargs)  # type: ignore[arg-type]


def test_retry_delay_honors_retry_after_ms() -> None:
    """retry-after-ms header is used directly (milliseconds)."""
    error = _rate_limit("slow", response_headers={"retry-after-ms": "1500"})
    assert retry_delay(1, error=error) == pytest.approx(1.5)


def test_retry_delay_honors_retry_after_seconds() -> None:
    """retry-after header in seconds is converted to a delay."""
    error = _rate_limit("slow", response_headers={"retry-after": "2"})
    assert retry_delay(1, error=error) == pytest.approx(2.0)


def test_retry_delay_honors_retry_after_http_date() -> None:
    """retry-after as HTTP-date is parsed against the current time."""
    target = time.time() + 5
    http_date = email.utils.formatdate(target, usegmt=True)
    error = _rate_limit("slow", response_headers={"retry-after": http_date})
    assert retry_delay(1, error=error) == pytest.approx(5.0, abs=1.0)


def test_retry_delay_caps_server_delay_at_max() -> None:
    """Server-requested delays are capped at RETRY_MAX_DELAY (OpenCode)."""
    assert RETRY_MAX_DELAY == 2_147_483_647
    error = _rate_limit("slow", response_headers={"retry-after-ms": "9999999999"})
    assert retry_delay(1, error=error) == pytest.approx(RETRY_MAX_DELAY / 1000.0)


@pytest.mark.parametrize(
    "message",
    [
        "insufficient_quota: you exceeded your quota",
        "Billing hard limit reached",
        "quota exceeded for project",
        "out of budget this month",
        "FreeUsageLimitError: free tier exhausted",
        "GoUsageLimitError: plan limit reached",
        "Monthly usage limit reached, top up",
        "switch to available balance usage",
        "Too many tokens per day, please wait before trying again.",
    ],
)
def test_quota_billing_errors_are_never_retried(message: str) -> None:
    """Quota/billing exhaustion fails fast, even on 429/5xx-like errors."""
    assert NON_RETRYABLE_MESSAGE_PATTERNS
    assert not is_retryable_provider_error(ProviderRateLimitError(message))
    assert not is_retryable_provider_error(
        ProviderResponseError(message, status_code=503)
    )
    assert not is_retryable_provider_error(RuntimeError(message))


def test_quota_in_response_body_is_not_retried() -> None:
    """Quota text hidden in response_body also disables retries."""
    error = ProviderResponseError(
        "upstream",
        status_code=503,
        response_body="insufficient_quota in body",
    )
    assert not is_retryable_provider_error(error)


def test_should_retry_header_true_forces_retry() -> None:
    """x-should-retry: true forces a retry even for a plain 400 error."""
    error = ProviderResponseError(
        "bad request",
        status_code=400,
        response_headers={"x-should-retry": "true"},
    )
    assert is_retryable_provider_error(error)


def test_should_retry_header_false_blocks_retry() -> None:
    """x-should-retry: false blocks retries even on 429/5xx errors."""
    rate_limited = ProviderRateLimitError(
        "slow down",
        status_code=429,
        response_headers={"x-should-retry": "false"},
    )
    assert not is_retryable_provider_error(rate_limited)
    server_error = ProviderResponseError(
        "upstream",
        status_code=503,
        response_headers={"X-Should-Retry": "false"},
    )
    assert not is_retryable_provider_error(server_error)


def test_status_500_and_above_retry() -> None:
    """5xx provider responses are retryable; auth never is."""
    assert is_retryable_provider_error(ProviderResponseError("boom", status_code=500))
    assert is_retryable_provider_error(
        ProviderResponseError("boom", status_code=500, is_retryable=False)
    )
    assert not is_retryable_provider_error(ProviderAuthError("denied", status_code=401))
    assert not is_retryable_provider_error(
        ProviderAuthError("forbidden", status_code=403)
    )


def test_is_retryable_flag_true_retries_without_pattern() -> None:
    """OpenCode isRetryable=true retries even without 5xx or message match."""
    assert is_retryable_provider_error(ProviderResponseError("oops", is_retryable=True))


def test_should_retry_header_false_wins_over_is_retryable_flag() -> None:
    """x-should-retry: false still blocks an is_retryable=True 5xx error."""
    error = ProviderResponseError(
        "upstream",
        status_code=503,
        response_headers={"x-should-retry": "false"},
        is_retryable=True,
    )
    assert not is_retryable_provider_error(error)


def test_overflow_never_retried_despite_should_retry_hint() -> None:
    """Overflow with x-should-retry:true still fails fast (parity)."""
    overflow_hint = ProviderResponseError(
        "busy",
        status_code=503,
        response_headers={"x-should-retry": "true"},
        response_body="too many tokens",
    )
    assert not is_retryable_provider_error(overflow_hint)
    overflow_limit = ProviderRateLimitError(
        "slow",
        status_code=429,
        response_headers={"x-should-retry": "true"},
        response_body="prompt is too long",
    )
    # Rate-limit types are never overflow, even with overflow-like bodies.
    assert is_retryable_provider_error(overflow_limit)
