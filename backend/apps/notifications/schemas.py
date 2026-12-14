"""Public native-device contracts; handles and secrets are never echoed."""

from __future__ import annotations

import uuid
from typing import Literal

from ninja import Schema
from pydantic import Field, field_validator

from .encryption import b64url_decode, decode_auth_secret, decode_receiver_key

#: Proxy handles are opaque base64url; the proxy accepts up to this length.
HANDLE_MAX_LENGTH = 8192
_HANDLE = r"^[A-Za-z0-9_-]*$"
#: Length of the activity key: 32 random bytes, unpadded base64url.
ACTIVITY_KEY_LENGTH = 43


class DeviceRegistrationIn(Schema):
    """Opt-ins plus this installation's push proxy handle and encryption key."""

    platform: Literal["ios", "android"]
    push_handle: str = Field(default="", max_length=HANDLE_MAX_LENGTH, pattern=_HANDLE)
    encryption_key: str = Field(default="", max_length=100)
    auth_secret: str = Field(default="", max_length=32)
    notifications_enabled: bool = False
    live_activities_enabled: bool = False
    #: The push-to-start token's handle; empty before iOS 17.2.
    activity_start_handle: str = Field(
        default="", max_length=HANDLE_MAX_LENGTH, pattern=_HANDLE
    )
    #: The key the app's native code reports the shown Live Activity with.
    activity_key: str = Field(default="", max_length=ACTIVITY_KEY_LENGTH)

    @field_validator("encryption_key")
    @classmethod
    def validate_encryption_key(cls, value: str) -> str:
        """Only valid P-256 receiver keys can be encrypted to."""
        if value:
            decode_receiver_key(value)
        return value

    @field_validator("auth_secret")
    @classmethod
    def validate_auth_secret(cls, value: str) -> str:
        """RFC 8291 auth secrets are 16 random bytes."""
        if value:
            decode_auth_secret(value)
        return value

    @field_validator("activity_key")
    @classmethod
    def validate_activity_key(cls, value: str) -> str:
        """Activity keys are 32 random bytes."""
        if value and len(b64url_decode(value)) != 32:
            raise ValueError("The activity key must be 32 bytes")
        return value


class ActivityRegistrationIn(Schema):
    """The shown Live Activity's token handle; empty when none is shown."""

    push_handle: str = Field(default="", max_length=HANDLE_MAX_LENGTH, pattern=_HANDLE)


class PushCapabilitiesOut(Schema):
    """The push proxy this server uses and the key it signs with (null: off)."""

    proxy_url: str | None
    server_key: str | None


class DeviceOut(Schema):
    """A registered installation and what it opted into."""

    id: uuid.UUID
    notifications_enabled: bool
    live_activities_enabled: bool


class ActivityRowOut(Schema):
    """One run on the Live Activity: running, waiting or checked off."""

    sessionId: str  # noqa: N815 -- shared native widget wire format
    workspaceId: str  # noqa: N815 -- native widget wire format
    title: str
    workspaceName: str  # noqa: N815 -- native widget wire format
    phase: Literal[
        "running",
        "waiting_for_approval",
        "waiting_for_input",
        "completed",
        "error",
        "interrupted",
    ]
    finishedAt: str | None  # noqa: N815 -- native widget wire format


class ActivitySnapshotOut(Schema):
    """The Live Activity of one installation, as the native widget renders it."""

    organizationId: str  # noqa: N815 -- native widget wire format
    deviceId: str  # noqa: N815 -- native widget wire format
    activeCount: int  # noqa: N815 -- native widget wire format
    finishedCount: int  # noqa: N815 -- native widget wire format
    activities: list[ActivityRowOut]
    updatedAt: str  # noqa: N815 -- native widget wire format
