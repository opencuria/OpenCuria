"""VAPID authentication: header parsing, claims, algorithms and expiry."""

from __future__ import annotations

import time

import jwt
import pytest

from push_proxy.encoding import b64url_decode, b64url_encode
from push_proxy.vapid import VapidError, authenticate

from .conftest import PUBLIC_URL, Backend


def test_vapid_accepts_whitespace_variants_and_rejects_extra_params():
    backend = Backend()
    token = jwt.encode(
        {"aud": PUBLIC_URL, "exp": int(time.time()) + 60},
        backend.private_key,
        algorithm="ES256",
    )
    sender = authenticate(f"vapid  t={token} ,k={backend.server_key}", PUBLIC_URL)
    assert sender.thumbprint
    assert (
        authenticate(f"Vapid k={backend.server_key}, t={token}", PUBLIC_URL) == sender
    )
    for header in (
        f"vapid t={token}, k={backend.server_key}, x=1",
        f"vapid t={token}; k={backend.server_key}",
        f"vapid t={token}",
        None,
    ):
        with pytest.raises(VapidError):
            authenticate(header, PUBLIC_URL)


def test_vapid_requires_expiry_and_audience():
    backend = Backend()
    for claims in ({"aud": PUBLIC_URL}, {"exp": int(time.time()) + 60}):
        token = jwt.encode(claims, backend.private_key, algorithm="ES256")
        with pytest.raises(VapidError):
            authenticate(f"vapid t={token}, k={backend.server_key}", PUBLIC_URL)


def test_vapid_accepts_an_optional_contact():
    backend = Backend()
    token = jwt.encode(
        {"aud": PUBLIC_URL, "exp": int(time.time()) + 60, "sub": "mailto:a@b.test"},
        backend.private_key,
        algorithm="ES256",
    )
    assert authenticate(f"vapid t={token}, k={backend.server_key}", PUBLIC_URL)


@pytest.mark.parametrize(
    "claims",
    [
        {"aud": [PUBLIC_URL, "https://other.example"]},
        {"aud": f"{PUBLIC_URL}/"},
        {"aud": f"{PUBLIC_URL}:443"},
        {"aud": PUBLIC_URL.upper()},
        {"exp": float(int(time.time()) + 60)},
        {"exp": True},
        {"exp": str(int(time.time()) + 60)},
        {"sub": 42},
    ],
)
def test_vapid_claims_must_match_exactly(claims):
    backend = Backend()
    token = jwt.encode(
        {"aud": PUBLIC_URL, "exp": int(time.time()) + 60, **claims},
        backend.private_key,
        algorithm="ES256",
    )
    with pytest.raises(VapidError):
        authenticate(f"vapid t={token}, k={backend.server_key}", PUBLIC_URL)


def test_vapid_refuses_other_algorithms_and_keys():
    backend = Backend()
    claims = {"aud": PUBLIC_URL, "exp": int(time.time()) + 60}
    raw_key = b64url_decode(backend.server_key)
    for token in (
        jwt.encode(claims, "", algorithm="none"),
        # Algorithm confusion: the public key as an HMAC secret.
        jwt.encode(claims, raw_key, algorithm="HS256"),
    ):
        with pytest.raises(VapidError):
            authenticate(f"vapid t={token}, k={backend.server_key}", PUBLIC_URL)
    token = jwt.encode(claims, backend.private_key, algorithm="ES256")
    compressed = b64url_encode(bytes([2 + raw_key[-1] % 2]) + raw_key[1:33])
    for header in (
        f"vapid t={token}, k={compressed}",
        f"vapid t={token}, k={backend.server_key}=",
        f"vapid t={token}, t={token}, k={backend.server_key}",
        f"vapid t={token}, k={backend.server_key}" + " " * 2048,
    ):
        with pytest.raises(VapidError):
            authenticate(header, PUBLIC_URL)


def test_vapid_expiry_window_allows_a_minute_of_clock_skew():
    backend = Backend()
    now = time.time()

    def header(expires: int) -> str:
        token = jwt.encode(
            {"aud": PUBLIC_URL, "exp": expires}, backend.private_key, algorithm="ES256"
        )
        return f"vapid t={token}, k={backend.server_key}"

    assert authenticate(header(int(now) - 30), PUBLIC_URL, now)
    assert authenticate(header(int(now) + 24 * 3600 + 30), PUBLIC_URL, now)
    for expires in (int(now) - 120, int(now) + 24 * 3600 + 120):
        with pytest.raises(VapidError):
            authenticate(header(expires), PUBLIC_URL, now)
