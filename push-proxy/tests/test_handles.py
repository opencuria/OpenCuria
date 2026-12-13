"""Handle sealing: deterministic round trips, tampering is rejected."""

from __future__ import annotations

import json
import os

import pytest
from cryptography.hazmat.primitives.ciphers.aead import AESSIV

from push_proxy.encoding import b64url_decode, b64url_encode
from push_proxy.handles import (
    _ASSOCIATED_DATA,
    HANDLE_VERSION,
    Destination,
    HandleSealer,
)

DESTINATION = Destination(
    platform="ios",
    app_id="com.opencuria.mobile",
    environment="production",
    kind="alert",
    token="ab" * 32,
    server="thumbprint",
)


def test_handles_round_trip_deterministically_and_reject_tampering():
    sealer = HandleSealer([os.urandom(64)])
    handle = sealer.seal(DESTINATION)
    assert sealer.seal(DESTINATION) == handle
    assert sealer.open(handle) == DESTINATION
    raw = bytearray(b64url_decode(handle))
    raw[-1] ^= 1
    assert sealer.open(b64url_encode(bytes(raw))) is None
    raw = bytearray(b64url_decode(handle))
    raw[0] = 2
    assert sealer.open(b64url_encode(bytes(raw))) is None
    assert sealer.open("!!") is None
    assert HandleSealer([os.urandom(64)]).open(handle) is None


def _sealed(key: bytes, fields: dict[str, object]) -> str:
    """Seal arbitrary JSON as a handle, the way only a key holder could."""
    sealed = AESSIV(key).encrypt(json.dumps(fields).encode(), _ASSOCIATED_DATA)
    return b64url_encode(bytes([HANDLE_VERSION]) + sealed)


@pytest.mark.parametrize(
    "change",
    [
        {"extra": "field"},
        {"platform": "web"},
        {"token": 1234},
        {"server": None},
    ],
)
def test_sealed_destinations_outside_the_schema_open_to_nothing(change):
    """A validly sealed but malformed destination is refused, not coerced."""
    key = os.urandom(64)
    fields = {**vars(DESTINATION), **change}

    assert HandleSealer([key]).open(_sealed(key, vars(DESTINATION))) == DESTINATION
    assert HandleSealer([key]).open(_sealed(key, fields)) is None


def test_sealed_destinations_missing_a_field_open_to_nothing():
    key = os.urandom(64)
    fields = {
        name: value for name, value in vars(DESTINATION).items() if name != "kind"
    }

    assert HandleSealer([key]).open(_sealed(key, fields)) is None


#: A handle sealed by an earlier release: backends store handles, so the
#: canonical plaintext (sorted keys, compact JSON) and the layout must never
#: change, or every registered device would get a new handle.
GOLDEN_KEY = bytes(range(64))
GOLDEN_HANDLE = (
    "ARuX-rrZ5Tkd_oldMTZB67DYtumy6TM6-D8JJUOi0AuiL-5Zlivy9dQi11mDWjvMj45iHmmb0ArS8Q"
    "HZJM8XZAVG_4CgX6dryNcrjvoTQsHy3C0N6f2hEg25X6CHWWvWruz6Idh0g82vUIiQ1RVKfey0Op7A"
    "4k79khrtd7lkJNOlw3uL24KyzSzTrnQsfVJ7FQ6Cxp3Rb-Z8bJFJ7eh5nsqYRltFf_IAwmedXl5Ior"
    "MwO_YcInL0SWtjyrk2QJlxZwKHfLNSvR8mtTJ8AOg"
)


def test_handles_stay_stable_across_releases():
    sealer = HandleSealer([GOLDEN_KEY])

    assert sealer.seal(DESTINATION) == GOLDEN_HANDLE
    assert sealer.open(GOLDEN_HANDLE) == DESTINATION


def test_rotated_keys_still_open_the_handles_they_sealed():
    old, new = os.urandom(64), os.urandom(64)
    handle = HandleSealer([old]).seal(DESTINATION)
    rotated = HandleSealer([new, old])

    assert rotated.open(handle) == DESTINATION
    assert rotated.seal(DESTINATION) == HandleSealer([new]).seal(DESTINATION)
    assert HandleSealer([new]).open(handle) is None


def test_a_sealer_needs_a_key():
    with pytest.raises(ValueError, match=r"^At least one handle key is required$"):
        HandleSealer([])
