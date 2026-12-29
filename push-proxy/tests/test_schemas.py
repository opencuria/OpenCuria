"""Validation rules of the wire models (registrations and pushes)."""

from __future__ import annotations

import math
import os

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from pydantic import ValidationError

from push_proxy.encoding import b64url_encode
from push_proxy.schemas import (
    APNS_TOKEN_MAX_LENGTH,
    APP_ID_MAX_LENGTH,
    MAX_EPOCH,
    PushIn,
    RegistrationIn,
)

from .conftest import ANDROID_APP, APNS_TOKEN, FCM_TOKEN, IOS_APP, Backend

Fields = dict[str, str | int | bool | None]


def _registration(backend: Backend, **overrides: str | int) -> RegistrationIn:
    fields: Fields = {
        "platform": "ios",
        "app_id": IOS_APP,
        "token": APNS_TOKEN,
        "server_key": backend.server_key,
        **overrides,
    }
    return RegistrationIn.model_validate(fields)


def _refusal(error: ValidationError) -> str:
    """Return the one validation message of a refused model."""
    (detail,) = error.errors()
    return detail["msg"]


def _record(
    *, body: int = 120, record_size: int = 4096, idlen: int = 65, key_form: int = 4
) -> str:
    """Return base64url bytes laid out as an aes128gcm record (RFC 8188)."""
    header = (
        os.urandom(16)
        + record_size.to_bytes(4, "big")
        + bytes([idlen, key_form])
        + os.urandom(64)
    )
    return b64url_encode(header + os.urandom(body))


def _push(**overrides: str | int | bool | None) -> PushIn:
    fields: Fields = {"handle": "h", "type": "alert", "payload": _record()}
    return PushIn.model_validate({**fields, **overrides})


# --- Registrations ----------------------------------------------------------


@pytest.mark.parametrize("length", [32, APNS_TOKEN_MAX_LENGTH])
def test_ios_tokens_are_hex_within_the_apns_bounds(backend, length):
    registration = _registration(backend, token="aB" * (length // 2))

    assert registration.token == "aB" * (length // 2)
    assert (registration.environment, registration.kind) == ("production", "alert")


@pytest.mark.parametrize(
    "token", ["a" * 31, "a" * (APNS_TOKEN_MAX_LENGTH + 1), "g" * 64, FCM_TOKEN]
)
def test_ios_tokens_outside_the_apns_format_are_refused(backend, token):
    with pytest.raises(ValidationError) as refused:
        _registration(backend, token=token)

    assert _refusal(refused.value) == "Value error, Invalid APNs token"


def test_live_activities_register_on_ios_in_both_environments(backend):
    registration = _registration(backend, kind="activity", environment="sandbox")

    assert (registration.kind, registration.environment) == ("activity", "sandbox")


def test_android_takes_production_alerts_with_fcm_tokens(backend):
    registration = _registration(
        backend, platform="android", app_id=ANDROID_APP, token=FCM_TOKEN
    )

    assert registration.platform == "android"
    assert registration.token == FCM_TOKEN


@pytest.mark.parametrize(
    "overrides", [{"kind": "activity"}, {"environment": "sandbox"}]
)
def test_android_refuses_live_activities_and_sandbox(backend, overrides):
    with pytest.raises(ValidationError) as refused:
        _registration(
            backend,
            platform="android",
            app_id=ANDROID_APP,
            token=FCM_TOKEN,
            **overrides,
        )

    assert _refusal(refused.value) == (
        "Value error, Android supports production notifications only"
    )


@pytest.mark.parametrize(
    "token", ["fcm token", 'fcm"token', "fcm\\token", "fcmétoken", "fcm\ttoken"]
)
def test_fcm_tokens_are_printable_ascii_without_json_escapes(backend, token):
    with pytest.raises(ValidationError) as refused:
        _registration(backend, platform="android", app_id=ANDROID_APP, token=token)

    assert _refusal(refused.value) == "Value error, Invalid FCM token"


def _encoded(point: ec.EllipticCurvePublicKey, form: serialization.PublicFormat) -> str:
    return b64url_encode(point.public_bytes(serialization.Encoding.X962, form))


def test_server_keys_are_uncompressed_p256_points(backend):
    point = backend.private_key.public_key()
    compressed = _encoded(point, serialization.PublicFormat.CompressedPoint)
    off_curve = b64url_encode(b"\x04" + b"\x01" * 64)
    other_curve = _encoded(
        ec.generate_private_key(ec.SECP384R1()).public_key(),
        serialization.PublicFormat.UncompressedPoint,
    )

    assert _registration(backend).server_key == backend.server_key
    for server_key in (compressed, off_curve, other_curve, "not+base64url"):
        with pytest.raises(ValidationError):
            _registration(backend, server_key=server_key)


def test_app_ids_are_bounded_identifiers(backend):
    longest = "a" + "b" * (APP_ID_MAX_LENGTH - 1)

    assert _registration(backend, app_id=longest).app_id == longest
    for app_id in (longest + "c", ".leading.dot", "com.example/app", ""):
        with pytest.raises(ValidationError):
            _registration(backend, app_id=app_id)


@pytest.mark.parametrize(
    "overrides",
    [{"handle": "extra"}, {"token": 1234}, {"platform": "web"}, {"kind": "silent"}],
)
def test_registrations_are_strict_and_closed(backend, overrides):
    with pytest.raises(ValidationError):
        _registration(backend, **overrides)


# --- Pushes -----------------------------------------------------------------


def test_one_aes128gcm_record_from_a_p256_sender_is_forwarded():
    payload = _record(body=120, record_size=120)

    assert _push(payload=payload).payload == payload


@pytest.mark.parametrize(
    ("payload", "message"),
    [
        (_record(body=16), "payload must be aes128gcm ciphertext (RFC 8291)"),
        (_record(idlen=64), "payload must be aes128gcm ciphertext (RFC 8291)"),
        (_record(key_form=2), "payload must be aes128gcm ciphertext (RFC 8291)"),
        (_record(body=17, record_size=17), "payload must be a single aes128gcm record"),
        (
            _record(body=121, record_size=120),
            "payload must be a single aes128gcm record",
        ),
        ("not base64!", "Invalid base64url value"),
    ],
)
def test_payloads_shaped_otherwise_are_refused(payload, message):
    with pytest.raises(ValidationError) as refused:
        _push(payload=payload)

    assert _refusal(refused.value) == f"Value error, {message}"


def test_the_shortest_record_is_accepted():
    payload = _record(body=17, record_size=18)

    assert _push(payload=payload).payload == payload


@pytest.mark.parametrize(
    "overrides",
    [
        {"collapse_id": "chat-1"},
        {"type": "activity_update", "timestamp": 10, "stale_date": 20, "urgent": True},
        {"type": "activity_end", "timestamp": 10, "dismissal_date": MAX_EPOCH},
        {"type": "activity_start", "timestamp": 10, "stale_date": 20},
        {"ttl": 86_400, "timestamp": None},
    ],
)
def test_alerts_and_activity_messages_take_their_own_fields(overrides):
    message = _push(**overrides)

    assert message.model_dump(include=set(overrides)) == overrides


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"timestamp": 1}, "Alerts do not take Live Activity dates"),
        ({"stale_date": 1}, "Alerts do not take Live Activity dates"),
        ({"dismissal_date": 1}, "Alerts do not take Live Activity dates"),
        ({"urgent": True}, "Alerts are always delivered at once"),
        (
            {"type": "activity_update", "timestamp": 1, "collapse_id": "c"},
            "Live Activity updates always replace each other",
        ),
        ({"type": "activity_end"}, "Live Activity updates need a timestamp"),
        (
            {"type": "activity_update", "timestamp": 1, "dismissal_date": 2},
            "Only activity_end takes a dismissal_date",
        ),
        (
            {"type": "activity_start", "timestamp": 1, "dismissal_date": 2},
            "Only activity_end takes a dismissal_date",
        ),
        (
            {"type": "activity_start", "timestamp": 1, "collapse_id": "c"},
            "Live Activity updates always replace each other",
        ),
        ({"type": "activity_start"}, "Live Activity updates need a timestamp"),
    ],
)
def test_live_activity_rules_refuse_mixed_messages(overrides, message):
    with pytest.raises(ValidationError) as refused:
        _push(**overrides)

    assert _refusal(refused.value) == f"Value error, {message}"


@pytest.mark.parametrize(
    "overrides",
    [
        {"ttl": 86_401},
        {"ttl": -1},
        {"type": "activity_update", "timestamp": MAX_EPOCH + 1},
        {"collapse_id": ""},
        {"collapse_id": "x" * 65},
        {"handle": ""},
    ],
)
def test_push_fields_are_bounded(overrides):
    with pytest.raises(ValidationError):
        _push(**overrides)


def test_the_contract_schema_states_the_activity_rules_and_the_payload_floor():
    schema = PushIn.model_json_schema()
    null = {"type": "null"}

    assert schema["allOf"] == [
        {
            "if": {"properties": {"type": {"enum": ["alert"]}}},
            "then": {
                "properties": {
                    "timestamp": null,
                    "stale_date": null,
                    "dismissal_date": null,
                    "urgent": {"const": False},
                }
            },
        },
        {
            "if": {
                "properties": {
                    "type": {
                        "enum": ["activity_start", "activity_update", "activity_end"]
                    }
                }
            },
            "then": {
                "properties": {"collapse_id": null, "timestamp": {"type": "integer"}},
                "required": ["timestamp"],
            },
        },
        {
            "if": {
                "properties": {"type": {"enum": ["activity_start", "activity_update"]}}
            },
            "then": {"properties": {"dismissal_date": null}},
        },
    ]
    assert schema["properties"]["payload"]["minLength"] == math.ceil(103 * 4 / 3)
