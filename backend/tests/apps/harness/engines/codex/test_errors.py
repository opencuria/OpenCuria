"""Which failures of a turn the user is told about, and in which words."""

from __future__ import annotations

import pytest

from apps.harness.engines.codex.errors import (
    BROKEN_OFF,
    CodexTurnError,
    FailureReason,
    failure_reason,
)


@pytest.mark.parametrize(
    ("info", "reason"),
    [
        ("usageLimitExceeded", FailureReason.USAGE_LIMIT),
        ("apiKeySpendLimitExceeded", FailureReason.SPENDING_LIMIT),
        ("projectSpendLimitExceeded", FailureReason.SPENDING_LIMIT),
        ("organizationSpendLimitExceeded", FailureReason.SPENDING_LIMIT),
        ("gatewaySpendLimitExceeded", FailureReason.SPENDING_LIMIT),
        ("unauthorized", FailureReason.SIGN_IN),
        ("serverOverloaded", FailureReason.BUSY),
        ("rateLimitExceeded", FailureReason.BUSY),
        ("contextWindowExceeded", FailureReason.CONTEXT),
        ("modelNotFound", FailureReason.MODEL),
        ("internalServerError", FailureReason.CONNECTION),
        ("other", FailureReason.UNKNOWN),
        ("notInventedYet", FailureReason.UNKNOWN),
        # The same as an object, as other kinds may come some day.
        ({"usageLimitExceeded": {}}, FailureReason.USAGE_LIMIT),
        ({"activeTurnNotSteerable": {"turnKind": "review"}}, FailureReason.UNKNOWN),
    ],
)
def test_the_kind_of_an_error_names_its_reason(info, reason):
    assert failure_reason(info) is reason


@pytest.mark.parametrize(
    "kind",
    [
        "httpConnectionFailed",
        "responseStreamConnectionFailed",
        "responseStreamDisconnected",
        "responseTooManyFailedAttempts",
    ],
)
@pytest.mark.parametrize(
    ("status", "reason"),
    [
        (None, FailureReason.CONNECTION),
        (200, FailureReason.CONNECTION),
        (408, FailureReason.CONNECTION),
        (500, FailureReason.CONNECTION),
        (503, FailureReason.CONNECTION),
        # The provider was reached: its answer is the reason.
        (401, FailureReason.SIGN_IN),
        (402, FailureReason.SPENDING_LIMIT),
        (429, FailureReason.BUSY),
        (400, FailureReason.UNKNOWN),
        (499, FailureReason.UNKNOWN),
    ],
)
def test_a_failed_connection_goes_by_its_status(kind, status, reason):
    assert failure_reason({kind: {"httpStatusCode": status}}) is reason


@pytest.mark.parametrize("detail", [None, "401", 401, [], {}, {"httpStatusCode": "x"}])
def test_a_connection_without_a_readable_status_just_failed(detail):
    assert failure_reason({"httpConnectionFailed": detail}) is FailureReason.CONNECTION
    assert failure_reason("httpConnectionFailed") is FailureReason.CONNECTION


@pytest.mark.parametrize(
    "info",
    [None, "", 7, True, [], ["usageLimitExceeded"], {}, {"a": 1, "b": 2}, {"x": None}],
)
def test_whatever_else_codex_sends_is_unknown(info):
    assert failure_reason(info) is FailureReason.UNKNOWN


@pytest.mark.parametrize("reason", FailureReason)
@pytest.mark.parametrize("provider", ["chatgpt", "openrouter", "another"])
def test_every_text_keeps_the_work_and_names_only_the_account_in_use(reason, provider):
    text = str(CodexTurnError(reason, provider))
    assert "; what the turn did in the workspace is kept. " in text
    assert "{" not in text
    assert ("ChatGPT" in text or "chatgpt" in text) <= (provider == "chatgpt")
    assert ("OpenRouter" in text) <= (provider == "openrouter")


def test_the_texts_say_what_helps():
    def text(reason: FailureReason) -> str:
        return str(CodexTurnError(reason, "chatgpt")).split("is kept. ")[1]

    limit = str(CodexTurnError(FailureReason.USAGE_LIMIT, "chatgpt"))
    assert limit.startswith("Your ChatGPT account has reached its usage limit;")
    assert limit.endswith("https://chatgpt.com/settings/usage")
    assert text(FailureReason.CONTEXT) == "Start a new chat to continue."
    assert text(FailureReason.MODEL).startswith("Choose another model")
    assert text(FailureReason.BUSY).startswith("Wait a moment")
    assert text(FailureReason.SIGN_IN).startswith("Reconnect it under Settings")
    assert text(FailureReason.SPENDING_LIMIT).startswith("Change that at ChatGPT")
    assert text(FailureReason.CONNECTION) == "Send another message to try again."
    unknown = str(CodexTurnError(FailureReason.UNKNOWN, "chatgpt"))
    assert unknown == f"Codex turn failed; {BROKEN_OFF}"
