"""Fixed public recovery guidance, separate from secret-bearing protocol errors."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from enum import StrEnum

from apps.harness.json_types import is_object


class CodexRecoveryError(RuntimeError):
    """A safe actionable failure; native workspace side effects are not retried."""


_KEPT = "what the turn did in the workspace is kept."
#: Ends the message of a turn that broke off in the middle.
BROKEN_OFF = f"{_KEPT} Send another message to continue."
#: The message of a turn that broke off before Codex began it.
NOT_BEGUN = (
    "Codex could not start the turn, so nothing was done. Send your message again."
)
#: The message of a turn whose ChatGPT account could not be signed in.
SIGNED_OUT = (
    "ChatGPT no longer accepts the connected account, so nothing was done. "
    "Reconnect it under Settings → Provider & Models, then send your message again."
)


class FailureReason(StrEnum):
    """Why the provider ended a turn, as far as the user can do something about it."""

    USAGE_LIMIT = "usage_limit"
    SPENDING_LIMIT = "spending_limit"
    SIGN_IN = "sign_in"
    BUSY = "busy"
    CONTEXT = "context"
    MODEL = "model"
    CONNECTION = "connection"
    UNKNOWN = "unknown"


_KINDS: Mapping[str, FailureReason] = {
    "usageLimitExceeded": FailureReason.USAGE_LIMIT,
    "apiKeySpendLimitExceeded": FailureReason.SPENDING_LIMIT,
    "projectSpendLimitExceeded": FailureReason.SPENDING_LIMIT,
    "organizationSpendLimitExceeded": FailureReason.SPENDING_LIMIT,
    "gatewaySpendLimitExceeded": FailureReason.SPENDING_LIMIT,
    "unauthorized": FailureReason.SIGN_IN,
    "serverOverloaded": FailureReason.BUSY,
    "rateLimitExceeded": FailureReason.BUSY,
    "contextWindowExceeded": FailureReason.CONTEXT,
    "modelNotFound": FailureReason.MODEL,
    "httpConnectionFailed": FailureReason.CONNECTION,
    "responseStreamConnectionFailed": FailureReason.CONNECTION,
    "responseStreamDisconnected": FailureReason.CONNECTION,
    "responseTooManyFailedAttempts": FailureReason.CONNECTION,
    "internalServerError": FailureReason.CONNECTION,
}
#: HTTP statuses that say more than "the connection failed", which is all that Codex
#: makes of them.
_STATUSES: Mapping[int, FailureReason] = {
    401: FailureReason.SIGN_IN,
    402: FailureReason.SPENDING_LIMIT,
    408: FailureReason.CONNECTION,
    429: FailureReason.BUSY,
}
_ACCOUNTS: Mapping[str, str] = {"chatgpt": "ChatGPT", "openrouter": "OpenRouter"}
_USAGE_PAGES: Mapping[str, str] = {
    "chatgpt": " Usage: https://chatgpt.com/settings/usage"
}
_TEXTS: Mapping[FailureReason, str] = {
    FailureReason.USAGE_LIMIT: (
        f"Your {{account}} account has reached its usage limit; {_KEPT} "
        "Send another message once the limit has reset.{usage_page}"
    ),
    FailureReason.SPENDING_LIMIT: (
        "Your {account} account has reached its spending limit or has no credits "
        f"left; {_KEPT} "
        "Change that at {account}, then send another message to continue."
    ),
    FailureReason.SIGN_IN: (
        f"{{account}} no longer accepts the connected account; {_KEPT} Reconnect it "
        "under Settings → Provider & Models, then send another message to continue."
    ),
    FailureReason.BUSY: (
        "The model is overloaded or gets too many requests right now; "
        f"{_KEPT} Wait a moment, then send another message to continue."
    ),
    FailureReason.CONTEXT: (
        "The chat no longer fits into the context window of the model; "
        f"{_KEPT} Start a new chat to continue."
    ),
    FailureReason.MODEL: (
        f"{{account}} does not offer this model to your account; {_KEPT} "
        "Choose another model, then send another message to continue."
    ),
    FailureReason.CONNECTION: (
        f"{{account}} could not be reached or broke off its answer; {_KEPT} "
        "Send another message to try again."
    ),
    FailureReason.UNKNOWN: f"Codex turn failed; {BROKEN_OFF}",
}


class CodexTurnError(CodexRecoveryError):
    """The provider ended the turn; tells why in our own words, never in its own."""

    def __init__(self, reason: FailureReason, provider_id: str) -> None:
        """Word *reason* for the account of *provider_id*."""
        super().__init__(
            _TEXTS[reason].format(
                account=_ACCOUNTS.get(provider_id, "The provider"),
                usage_page=_USAGE_PAGES.get(provider_id, ""),
            )
        )
        self.reason = reason
        #: When the account may be used again, if the provider said so.
        self.retry_at: datetime | None = None


def error_kind(info: object) -> tuple[str, int | None]:
    """Return the name and HTTP status of a ``codexErrorInfo``, whatever its form.

    Codex sends a name or an object with the name as its only key, and may add
    others: what is neither has no name.
    """
    if isinstance(info, str):
        return info, None
    if not is_object(info) or len(info) != 1:
        return "", None
    ((name, detail),) = info.items()
    status = detail.get("httpStatusCode") if is_object(detail) else None
    return name, status if isinstance(status, int) else None


def failure_reason(info: object) -> FailureReason:
    """Return why a turn failed from the ``codexErrorInfo`` of its error."""
    kind, status = error_kind(info)
    reason = _KINDS.get(kind, FailureReason.UNKNOWN)
    if reason is not FailureReason.CONNECTION or status is None:
        return reason
    refused = FailureReason.UNKNOWN if 400 <= status < 500 else reason
    return _STATUSES.get(status, refused)
