"""The push proxy client against the protocol contract in ``contracts/push``.

push-proxy generates the document from its request and response models and
fails on drift (push-proxy/tests/test_contract.py); the backend never imports
the proxy here. Every request the client sends is checked against ``PushIn``
here, in test_proxy.py and in every delivery test (``fake_proxy``); every answer
the contract allows has exactly one meaning for the outbox.
"""

import json

import pytest
from django.core.exceptions import ImproperlyConfigured

from apps.notifications.configuration import get_push_settings, normalize_proxy_url
from apps.notifications.encryption import (
    ACTIVITY_PADDED_SIZE,
    ALERT_PADDED_SIZE,
    encrypt,
)
from apps.notifications.policy import ACTIVITY_LIFETIME, ALERT_LIFETIME
from apps.notifications.proxy import (
    _TIMEOUT,
    MAX_RESPONSE_BYTES,
    REQUEST_SECONDS,
    ProxyMessage,
    classify,
    request_body,
)
from apps.notifications.schemas import (
    HANDLE_MAX_LENGTH,
    ActivityRegistrationIn,
    DeviceRegistrationIn,
)
from apps.notifications.vapid import TOKEN_LIFETIME

from .conftest import PROXY_URL, PUSH_CONTRACT, PUSH_REQUEST, contract_validator

CONSTANTS = PUSH_CONTRACT["x-constants"]
ERROR_STATUS: dict[str, int] = PUSH_CONTRACT["x-error-status"]
#: What the outbox does with each error answer of the contract.
MEANING = {
    "invalid_handle": "invalid",
    "unregistered": "invalid",
    "rate_limited": "retry",
    "provider_unavailable": "retry",
    "internal_error": "retry",
    "provider_rejected": "failed",
    "invalid_request": "failed",
    "unauthorized": "failed",
    "request_timeout": "retry",
    "payload_too_large": "failed",
    "unsupported_app": "failed",
    "wrong_handle_kind": "failed",
}


def test_every_contract_error_has_a_meaning() -> None:
    assert set(MEANING) == set(ERROR_STATUS)


@pytest.mark.parametrize("code", sorted(ERROR_STATUS))
@pytest.mark.parametrize("provider_code", ["", "apns_unregistered"])
def test_every_contract_answer_has_one_backend_meaning(
    code: str, provider_code: str
) -> None:
    status = ERROR_STATUS[code]
    answer = {"error": code, "detail": "Field paths only"}
    if provider_code:
        answer["provider_code"] = provider_code
    contract_validator("ErrorOut").validate(answer)
    body = json.dumps(answer).encode()
    retry_after = "7" if code in PUSH_CONTRACT["x-retry-after"] else ""

    result = classify(status, body, retry_after)

    assert len(body) <= MAX_RESPONSE_BYTES
    assert result.status == MEANING[code]
    assert result.retry_after == (7 if retry_after and result.status == "retry" else 0)
    expected_code = f"proxy_{status}_{code}"
    if provider_code:
        expected_code += f":{provider_code}"
    assert result.code == expected_code


def test_the_success_answer_means_sent() -> None:
    answer = {"status": "sent"}
    contract_validator("PushOut").validate(answer)

    assert classify(200, json.dumps(answer).encode()).status == "sent"


@pytest.mark.parametrize(
    "kind",
    [
        "alert",
        "android_activity",
        "activity_start",
        "activity_update",
        "activity_end",
    ],
)
def test_largest_messages_fit_the_proxy_and_provider_limits(device_keys, kind) -> None:
    def seal(size: int) -> str:
        return encrypt(
            b"x" * size,
            receiver_key=device_keys.public,
            auth_secret=device_keys.auth_secret,
            padded_size=size,
        )

    handle = "h" * HANDLE_MAX_LENGTH
    latest = 4_102_444_800
    ttl = int(max(ALERT_LIFETIME, ACTIVITY_LIFETIME).total_seconds())
    message = {
        "alert": ProxyMessage(
            handle, "alert", seal(ALERT_PADDED_SIZE), ttl, collapse_id="c" * 32
        ),
        "android_activity": ProxyMessage(
            handle, "alert", seal(ACTIVITY_PADDED_SIZE), ttl
        ),
        "activity_start": ProxyMessage(
            handle,
            "activity_start",
            seal(ACTIVITY_PADDED_SIZE),
            ttl,
            timestamp=latest,
            stale_date=latest,
        ),
        "activity_update": ProxyMessage(
            handle,
            "activity_update",
            seal(ACTIVITY_PADDED_SIZE),
            ttl,
            timestamp=latest,
            stale_date=latest,
            urgent=True,
        ),
        "activity_end": ProxyMessage(
            handle,
            "activity_end",
            seal(ACTIVITY_PADDED_SIZE),
            ttl,
            timestamp=latest,
            dismissal_date=latest,
        ),
    }[kind]
    body = request_body(message)

    PUSH_REQUEST.validate(body)
    assert len(message.payload) <= CONSTANTS["PAYLOAD_BUDGET"][message.type]
    assert len(json.dumps(body).encode()) <= CONSTANTS["PUSH_BODY_LIMIT"]


def test_every_handle_the_proxy_issues_is_a_valid_backend_handle() -> None:
    issued = CONSTANTS["HANDLE_MAX_LENGTH"]
    accepted = PUSH_CONTRACT["$defs"]["PushIn"]["properties"]["handle"]["maxLength"]
    longest = "A" * issued

    assert issued <= HANDLE_MAX_LENGTH <= accepted
    DeviceRegistrationIn(
        platform="ios", push_handle=longest, remote_start_handle=longest
    )
    ActivityRegistrationIn(push_handle=longest)


def test_vapid_tokens_meet_the_proxy_limits(push_settings) -> None:
    header, _ = get_push_settings().identity.authorization(PROXY_URL)

    assert CONSTANTS["VAPID_MAX_TOKEN_LIFETIME"] >= TOKEN_LIFETIME
    assert len(header) <= CONSTANTS["VAPID_MAX_HEADER_LENGTH"]
    assert header.startswith("vapid t=")


def test_the_proxy_answers_before_the_client_gives_up() -> None:
    """The client never retries a message the proxy may still deliver."""
    assert _TIMEOUT.read is not None
    assert CONSTANTS["DELIVERY_TIMEOUT"] < _TIMEOUT.read <= REQUEST_SECONDS


@pytest.mark.parametrize(
    "example", PUSH_CONTRACT["x-origins"], ids=lambda example: example["url"]
)
def test_both_sides_derive_the_same_vapid_audience(example) -> None:
    if example["origin"] is None:
        with pytest.raises(ImproperlyConfigured):
            normalize_proxy_url(example["url"])
    else:
        assert normalize_proxy_url(example["url"]) == example["origin"]
