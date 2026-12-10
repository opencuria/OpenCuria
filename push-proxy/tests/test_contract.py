"""The committed contract document matches the models and rules it is built from."""

from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path
from typing import get_args

import jsonschema
import pytest
from pydantic import ValidationError

from push_proxy import contract
from push_proxy.app import (
    APNS_PAYLOAD_LIMIT,
    FCM_DATA_LIMIT,
    ApiError,
    _apns_notification,
    _fcm_data_json,
    payload_budget,
)
from push_proxy.handles import Destination
from push_proxy.schemas import (
    ERROR_STATUS,
    HANDLE_LIMIT,
    PAYLOAD_LIMIT,
    TOKEN_MAX_LENGTH,
    ErrorCode,
    MessageType,
    PushIn,
)

from .conftest import ANDROID_APP, ciphertext

#: The committed document; test_committed_contract_is_current keeps it current.
DOCUMENT = json.loads(contract.CONTRACT_PATH.read_text())
Body = Mapping[str, str | int | bool | None]


def test_committed_contract_is_current() -> None:
    assert contract.CONTRACT_PATH.read_text() == contract.render(), (
        f"contracts/push/proxy.schema.json is out of date; run `{contract.COMMAND}`."
    )
    assert contract.main(["--check"]) == 0


def _push_in_validator() -> jsonschema.Draft202012Validator:
    schema = {**DOCUMENT, "$ref": "#/$defs/PushIn"}
    jsonschema.Draft202012Validator.check_schema(schema)
    return jsonschema.Draft202012Validator(schema)


def _model_accepts(body: Body) -> bool:
    try:
        PushIn.model_validate(body)
    except ValidationError:
        return False
    return True


ALERT = {"handle": "h", "type": "alert", "payload": ciphertext()}
UPDATE = {**ALERT, "type": "activity_update", "timestamp": 10}
END = {**UPDATE, "type": "activity_end"}


@pytest.mark.parametrize(
    "body",
    [
        ALERT,
        {**ALERT, "collapse_id": "c", "urgent": False},
        {**ALERT, "timestamp": 1},
        {**ALERT, "stale_date": None},
        {**ALERT, "dismissal_date": 1},
        {**ALERT, "urgent": True},
        UPDATE,
        {**UPDATE, "stale_date": 20, "urgent": True},
        {**UPDATE, "timestamp": None},
        {key: value for key, value in UPDATE.items() if key != "timestamp"},
        {**UPDATE, "collapse_id": "c"},
        {**UPDATE, "dismissal_date": 20},
        END,
        {**END, "dismissal_date": 20, "collapse_id": None},
        {**END, "collapse_id": "c"},
        {**END, "timestamp": "10"},
        {**ALERT, "type": "other"},
        {**ALERT, "ttl": 86_401},
        {**ALERT, "collapse_id": "with space"},
        {**ALERT, "extra": 1},
        {**ALERT, "handle": ""},
    ],
)
def test_json_schema_rules_agree_with_the_validators(body: Body) -> None:
    """The document states validate_activity and the field limits faithfully."""
    assert _push_in_validator().is_valid(body) == _model_accepts(body)


@pytest.mark.parametrize("code", get_args(ErrorCode))
def test_every_error_code_answers_with_its_contract_status(code: ErrorCode) -> None:
    response = ApiError(code, "detail").response()

    assert response.status_code == DOCUMENT["x-error-status"][code]
    assert response.status_code == ERROR_STATUS[code]
    assert json.loads(bytes(response.body)) == {"error": code, "detail": "detail"}


def test_longest_handle_is_pushable(client, backend) -> None:
    """A registration never yields a handle that /v1/push would refuse."""
    registered = client.post(
        "/v1/registrations",
        json={
            "platform": "android",
            "app_id": ANDROID_APP,
            "token": "t" * TOKEN_MAX_LENGTH,
            "server_key": backend.server_key,
        },
    )
    assert registered.status_code == 201, registered.text
    handle = registered.json()["handle"]
    pushed = client.post(
        "/v1/push",
        json={"handle": handle, "type": "alert", "payload": ciphertext()},
        headers={"authorization": backend.authorization()},
    )

    assert len(handle) <= contract.longest_handle() <= HANDLE_LIMIT
    assert pushed.status_code == 200, pushed.text


@pytest.mark.parametrize("token", ['fcm:"quoted"', "fcm:back\\slash"])
def test_fcm_tokens_with_json_escapes_are_refused(client, backend, token) -> None:
    """Escaped characters would let a sealed handle outgrow the push limit."""
    response = client.post(
        "/v1/registrations",
        json={
            "platform": "android",
            "app_id": ANDROID_APP,
            "token": token,
            "server_key": backend.server_key,
        },
    )

    assert response.status_code == 400
    assert response.json()["error"] == "invalid_request"


def _frame(message_type: MessageType, payload: str) -> int:
    """Return the longest provider request built around *payload*."""
    activity = message_type != "alert"
    message = PushIn.model_construct(
        type=message_type,
        payload=payload,
        ttl=0,
        collapse_id=None,
        timestamp=4_102_444_800 if activity else None,
        stale_date=4_102_444_800 if activity else None,
        dismissal_date=4_102_444_800 if message_type == "activity_end" else None,
        urgent=False,
    )
    destination = Destination("ios", "a", "production", "alert", "t", "s")
    apns = len(_apns_notification(destination, message, 0).payload)
    if activity:
        return apns - APNS_PAYLOAD_LIMIT
    return max(
        apns - APNS_PAYLOAD_LIMIT,
        len(_fcm_data_json({"enc": payload})) - FCM_DATA_LIMIT,
    )


@pytest.mark.parametrize("message_type", get_args(MessageType))
def test_payload_budget_is_the_largest_ciphertext_providers_take(
    message_type: MessageType,
) -> None:
    budget = payload_budget(message_type)

    assert budget <= PAYLOAD_LIMIT
    assert _frame(message_type, "x" * budget) <= 0
    assert budget == PAYLOAD_LIMIT or _frame(message_type, "x" * (budget + 1)) > 0


def test_the_generator_is_left_out_of_the_image():
    """The relay's image carries the request handling, not this tool."""
    project = Path(contract.__file__).parents[1]
    ignored = (project / ".dockerignore").read_text().splitlines()

    assert "push_proxy/contract.py" in ignored
    assert "COPY push_proxy ./push_proxy" in (project / "Dockerfile").read_text()
