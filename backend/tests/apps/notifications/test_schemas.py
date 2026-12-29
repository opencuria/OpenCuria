"""Tests for the native device contracts: handles and keys are validated."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from apps.notifications.schemas import (
    HANDLE_MAX_LENGTH,
    ActivityRegistrationIn,
    DeviceRegistrationIn,
)
from tests.apps.notifications.conftest import DeviceKeys, activity_encryption


def test_a_registration_without_keys_opts_out_of_everything() -> None:
    """Defaults: no handle, no keys, nothing enabled."""
    registration = DeviceRegistrationIn.model_validate({"platform": "android"})

    assert (registration.push_handle, registration.encryption_key) == ("", "")
    assert registration.auth_secret == ""
    assert registration.activity_encryption_key == ""
    assert registration.activity_auth_secret == ""
    assert not registration.notifications_enabled
    assert not registration.live_activities_enabled


def test_valid_receiver_keys_and_auth_secrets_are_accepted(
    device_keys: DeviceKeys, activity_keys: DeviceKeys
) -> None:
    """A P-256 public key and a 16-byte auth secret pass unchanged."""
    registration = DeviceRegistrationIn.model_validate(
        {
            "platform": "ios",
            "push_handle": "abc_DEF-123",
            "encryption_key": device_keys.public,
            "auth_secret": device_keys.auth_secret,
            **activity_encryption(activity_keys),
        }
    )

    assert registration.encryption_key == device_keys.public
    assert registration.auth_secret == device_keys.auth_secret
    assert registration.activity_encryption_key == activity_keys.public
    assert registration.activity_auth_secret == activity_keys.auth_secret


@pytest.mark.parametrize(
    "change",
    [
        {"platform": "web"},
        {"push_handle": "with space"},
        {"push_handle": "a+b/c="},
        {"push_handle": "h" * (HANDLE_MAX_LENGTH + 1)},
        {"encryption_key": "BAAA"},
        {"encryption_key": "B" + "A" * 86},
        {"auth_secret": "c2hvcnQ"},
        {"auth_secret": "not base64url!"},
        {"activity_encryption_key": "BAAA"},
        {"activity_encryption_key": "B" + "A" * 86},
        {"activity_auth_secret": "c2hvcnQ"},
    ],
)
def test_invalid_handles_and_keys_are_refused(
    device_keys: DeviceKeys, change: dict[str, str]
) -> None:
    """Handles are base64url; keys must decode to a curve point / 16 bytes."""
    payload = {
        "platform": "ios",
        "push_handle": "handle",
        "encryption_key": device_keys.public,
        "auth_secret": device_keys.auth_secret,
        **change,
    }

    with pytest.raises(ValidationError):
        DeviceRegistrationIn.model_validate(payload)


@pytest.mark.parametrize("handle", ["has space", "h" * (HANDLE_MAX_LENGTH + 1)])
def test_activity_handles_are_base64url(handle: str) -> None:
    """An empty handle reports that no Live Activity is shown."""
    with pytest.raises(ValidationError):
        ActivityRegistrationIn.model_validate({"push_handle": handle})
    with pytest.raises(ValidationError):
        DeviceRegistrationIn.model_validate(
            {"platform": "ios", "remote_start_handle": handle}
        )

    for valid in ("", "h" * HANDLE_MAX_LENGTH):
        assert (
            ActivityRegistrationIn.model_validate({"push_handle": valid}).push_handle
            == valid
        )


@pytest.mark.parametrize("key", ["c2hvcnQ", "A" * 44, "has space" + "A" * 34])
def test_activity_keys_are_32_bytes(key: str) -> None:
    with pytest.raises(ValidationError):
        DeviceRegistrationIn.model_validate({"platform": "ios", "activity_key": key})

    valid = DeviceRegistrationIn.model_validate(
        {"platform": "ios", "activity_key": "A" * 43}
    )
    assert valid.activity_key == "A" * 43
