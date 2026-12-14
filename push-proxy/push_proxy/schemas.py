"""Wire contracts of the proxy API (protocol version 1)."""

from __future__ import annotations

import math
import re
from collections.abc import Mapping
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from pydantic.config import JsonDict, JsonValue

from .encoding import b64url_decode, decode_server_key

_HEX = re.compile(r"^[0-9a-fA-F]+$")
# Printable ASCII that JSON keeps as one character (no quote, no backslash):
# a handle seals the JSON of its destination, so escapes would let the
# longest FCM token outgrow the handle limit of PushIn.
_FCM_TOKEN = re.compile(r"^[\x21\x23-\x5b\x5d-\x7e]+$")
APP_ID_MAX_LENGTH = 255
_APP_ID = rf"^[A-Za-z0-9][A-Za-z0-9._-]{{0,{APP_ID_MAX_LENGTH - 1}}}$"
TOKEN_MAX_LENGTH = 4096
APNS_TOKEN_MAX_LENGTH = 512
HANDLE_LIMIT = 8192
PAYLOAD_LIMIT = 4096
# Live Activity dates are Unix seconds; 2100-01-01 bounds them.
MAX_EPOCH = 4_102_444_800
# aes128gcm (RFC 8188) header: salt(16) + rs(4) + idlen(1) + sender key(65).
_HEADER = 86
_MIN_CIPHERTEXT = _HEADER + 17

#: ``activity_start`` starts the app's Live Activity through its push-to-start
#: token (iOS 17.2+); the others update and end an activity through its own.
MessageType = Literal["alert", "activity_start", "activity_update", "activity_end"]
ErrorCode = Literal[
    "invalid_request",
    "unauthorized",
    "request_timeout",
    "invalid_handle",
    "unregistered",
    "payload_too_large",
    "unsupported_app",
    "wrong_handle_kind",
    "rate_limited",
    "internal_error",
    "provider_rejected",
    "provider_unavailable",
]
#: The one HTTP status of every error code.
ERROR_STATUS: Mapping[ErrorCode, int] = {
    "invalid_request": 400,
    "unauthorized": 401,
    "request_timeout": 408,
    "invalid_handle": 410,
    "unregistered": 410,
    "payload_too_large": 413,
    "unsupported_app": 422,
    "wrong_handle_kind": 422,
    "rate_limited": 429,
    "internal_error": 500,
    "provider_rejected": 502,
    "provider_unavailable": 503,
}
#: Error codes that always carry a Retry-After header (delay in seconds).
RETRY_AFTER_CODES: frozenset[ErrorCode] = frozenset(
    {"rate_limited", "provider_unavailable"}
)


class RegistrationIn(BaseModel):
    """A device or Live Activity token, sealed for one backend key."""

    model_config = ConfigDict(extra="forbid", strict=True)

    platform: Literal["ios", "android"]
    app_id: str = Field(pattern=_APP_ID)
    environment: Literal["production", "sandbox"] = "production"
    kind: Literal["alert", "activity"] = "alert"
    token: str = Field(min_length=1, max_length=TOKEN_MAX_LENGTH)
    server_key: str = Field(max_length=128)

    @field_validator("server_key")
    @classmethod
    def validate_server_key(cls, value: str) -> str:
        """Bind handles only to valid P-256 backend keys."""
        decode_server_key(value)
        return value

    @model_validator(mode="after")
    def validate_destination(self) -> RegistrationIn:
        """Live Activities exist on iOS only; tokens use each platform's format."""
        if self.platform == "android":
            if self.kind != "alert" or self.environment != "production":
                raise ValueError("Android supports production notifications only")
            if not _FCM_TOKEN.match(self.token):
                raise ValueError("Invalid FCM token")
        elif not (
            32 <= len(self.token) <= APNS_TOKEN_MAX_LENGTH and _HEX.match(self.token)
        ):
            raise ValueError("Invalid APNs token")
        return self


class RegistrationOut(BaseModel):
    """The sealed handle the app hands to its backend."""

    handle: str


_NULL: JsonDict = {"type": "null"}


def _when(
    types: list[JsonValue], *, required: tuple[str, ...] = (), **properties: JsonValue
) -> JsonDict:
    """JSON Schema: messages of *types* need *required* and match *properties*."""
    rule: JsonDict = {"properties": properties}
    if required:
        rule["required"] = list(required)
    return {"if": {"properties": {"type": {"enum": types}}}, "then": rule}


#: ``validate_activity`` in JSON Schema form, so the contract document carries
#: it (tests/test_contract.py checks both agree on examples).
_ACTIVITY_RULES: JsonDict = {
    "allOf": [
        _when(
            ["alert"],
            timestamp=_NULL,
            stale_date=_NULL,
            dismissal_date=_NULL,
            urgent={"const": False},
        ),
        _when(
            ["activity_start", "activity_update", "activity_end"],
            required=("timestamp",),
            collapse_id=_NULL,
            timestamp={"type": "integer"},
        ),
        _when(["activity_start", "activity_update"], dismissal_date=_NULL),
    ]
}


class PushIn(BaseModel):
    """One encrypted message for one handle."""

    model_config = ConfigDict(
        extra="forbid", strict=True, json_schema_extra=_ACTIVITY_RULES
    )

    handle: str = Field(min_length=1, max_length=HANDLE_LIMIT)
    type: MessageType
    payload: str = Field(
        max_length=PAYLOAD_LIMIT,
        # Enforced by validate_payload; stated for the contract document.
        json_schema_extra={
            "pattern": "^[A-Za-z0-9_-]+$",
            "minLength": math.ceil(_MIN_CIPHERTEXT * 4 / 3),
        },
    )
    ttl: int = Field(default=900, ge=0, le=86_400)
    collapse_id: str | None = Field(
        default=None, min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_-]+$"
    )
    timestamp: int | None = Field(default=None, ge=0, le=MAX_EPOCH)
    stale_date: int | None = Field(default=None, ge=0, le=MAX_EPOCH)
    dismissal_date: int | None = Field(default=None, ge=0, le=MAX_EPOCH)
    #: A Live Activity update the user waits for (a run finished or needs
    #: them), delivered at once instead of when it suits the device.
    urgent: bool = False

    @field_validator("payload")
    @classmethod
    def validate_payload(cls, value: str) -> str:
        """Only forward bytes shaped like one aes128gcm record from a P-256 sender."""
        raw = b64url_decode(value)
        if len(raw) < _MIN_CIPHERTEXT or raw[20] != 65 or raw[21] != 0x04:
            raise ValueError("payload must be aes128gcm ciphertext (RFC 8291)")
        record_size = int.from_bytes(raw[16:20], "big")
        if record_size < 18 or len(raw) - _HEADER > record_size:
            raise ValueError("payload must be a single aes128gcm record")
        return value

    @model_validator(mode="after")
    def validate_activity(self) -> PushIn:
        """Live Activity updates need a timestamp so iOS can order them."""
        dates = (self.timestamp, self.stale_date, self.dismissal_date)
        if self.type == "alert":
            if any(date is not None for date in dates):
                raise ValueError("Alerts do not take Live Activity dates")
            if self.urgent:
                raise ValueError("Alerts are always delivered at once")
        elif self.collapse_id is not None:
            raise ValueError("Live Activity updates always replace each other")
        elif self.timestamp is None:
            raise ValueError("Live Activity updates need a timestamp")
        elif self.type != "activity_end" and self.dismissal_date is not None:
            raise ValueError("Only activity_end takes a dismissal_date")
        return self


class PushOut(BaseModel):
    """The answer to a delivered message."""

    status: Literal["sent"] = "sent"


class ErrorOut(BaseModel):
    """Every error answer: a stable code, never request data.

    Empty fields are left out of the body.
    """

    error: ErrorCode
    detail: str = ""
    #: The provider's reason, e.g. ``apns_unregistered``.
    provider_code: str = ""
