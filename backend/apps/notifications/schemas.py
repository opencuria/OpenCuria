"""Public native-device contracts; handles and secrets are never echoed."""

from __future__ import annotations

import uuid
from typing import Literal

from ninja import Schema
from pydantic import AwareDatetime, ConfigDict, Field, field_validator
from pydantic.alias_generators import to_camel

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
    #: The push-to-start token's handle if the user wants runs to start the Live
    #: Activity while the app is closed (iOS 17.2 and later); the iPhone vibrates
    #: then. Earlier apps sent it unasked, as ``activity_start_handle``.
    remote_start_handle: str = Field(
        default="", max_length=HANDLE_MAX_LENGTH, pattern=_HANDLE
    )
    #: The key the app's native code reports the shown Live Activity with.
    activity_key: str = Field(default="", max_length=ACTIVITY_KEY_LENGTH)
    #: The Live Activity's own encryption key and auth secret: iOS keeps the
    #: installation's from the process that draws it. Earlier apps send none.
    activity_encryption_key: str = Field(default="", max_length=100)
    activity_auth_secret: str = Field(default="", max_length=32)

    @field_validator("encryption_key", "activity_encryption_key")
    @classmethod
    def validate_encryption_key(cls, value: str) -> str:
        """Only valid P-256 receiver keys can be encrypted to."""
        if value:
            decode_receiver_key(value)
        return value

    @field_validator("auth_secret", "activity_auth_secret")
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
    #: When it began: the shown one, also after iOS replaced its token, or the
    #: one that was dismissed.
    started_at: AwareDatetime | None = None
    #: None is shown because the user swiped it away.
    dismissed: bool = False


class PushCapabilitiesOut(Schema):
    """The push proxy this server uses and the key it signs with (null: off)."""

    proxy_url: str | None
    server_key: str | None


class DeviceOut(Schema):
    """A registered installation and what it opted into."""

    id: uuid.UUID
    notifications_enabled: bool
    live_activities_enabled: bool


class _WidgetSchema(Schema):
    """camelCase in JSON, the form the native widgets read."""

    model_config = ConfigDict(alias_generator=to_camel)


class ActivityRowOut(_WidgetSchema):
    """One run on the Live Activity: running, waiting or checked off."""

    session_id: str
    workspace_id: str
    title: str
    workspace_name: str
    phase: Literal[
        "running",
        "waiting_for_approval",
        "waiting_for_input",
        "completed",
        "error",
        "interrupted",
    ]
    started_at: str | None
    finished_at: str | None
    #: The agent's to-do list in this run; null without one.
    steps_done: int | None
    steps_total: int | None


class ActivitySnapshotOut(_WidgetSchema):
    """The Live Activity of one installation, as the native widget renders it."""

    organization_id: str
    device_id: str
    active_count: int
    finished_count: int
    activities: list[ActivityRowOut]
    updated_at: str
    #: When the state is too old to trust unless another one arrives.
    stale_at: str | None
    #: When the user swiped it away: only runs that began later show it again.
    dismissed_at: str | None
