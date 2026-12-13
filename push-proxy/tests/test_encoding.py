"""Strict base64url encoding and backend key validation."""

from __future__ import annotations

import pytest

from push_proxy.encoding import b64url_decode, b64url_encode, decode_server_key

from .conftest import Backend


def test_base64url_is_strict():
    assert b64url_decode(b64url_encode(b"\xff\xfe")) == b"\xff\xfe"
    for value in ("a+b", "ab==", "a", "a b", "abcde"):
        with pytest.raises(ValueError, match=r"^Invalid base64url value$"):
            b64url_decode(value)


@pytest.mark.parametrize(
    ("data", "encoded"),
    [
        (b"", ""),
        (b"\xfb", "-w"),
        (b"\xfb\xff", "-_8"),
        # Only padding is stripped, never a final data character.
        (b"\x00\x00\x17", "AAAX"),
        (b"\x00\x00\x17\x00\x00\x17", "AAAXAAAX"),
    ],
)
def test_base64url_drops_only_the_padding(data, encoded):
    assert b64url_encode(data) == encoded
    assert b64url_decode(encoded) == data


def test_server_keys_are_uncompressed_p256_points():
    raw = b64url_decode(Backend().server_key)

    assert decode_server_key(b64url_encode(raw)) == raw
    for invalid in (
        bytes([2 + raw[-1] % 2]) + raw[1:33],  # compressed form of the same point
        raw[:64],
        bytes([2]) + raw[1:],
        raw + b"\x00",
    ):
        with pytest.raises(
            ValueError, match=r"^Server keys are uncompressed P-256 points$"
        ):
            decode_server_key(b64url_encode(invalid))
