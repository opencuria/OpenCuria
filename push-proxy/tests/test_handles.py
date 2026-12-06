"""Handle sealing: deterministic round trips, tampering is rejected."""

from __future__ import annotations

import os

from push_proxy.encoding import b64url_decode, b64url_encode
from push_proxy.handles import Destination, HandleSealer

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
